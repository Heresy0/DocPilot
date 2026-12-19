import argparse
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from ..core.config import database_url, storage_root
from ..core.environment import required_env
from ..db.bootstrap import bootstrap_initial_tenant
from ..db.session import create_database_engine, create_session_factory
from ..retrieval.vectors import ContractVectors
from ..storage.local import recover_orphans
from ..storage.objects import Originals, reconcile
from ..workers.broker import run_consumer, run_relay
from ..workers.vector_backfill import backfill_vectors
from ..workers.worker import DocumentWorker


def upgrade(engine):
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    config.set_main_option("version_table", "contract_schema_version")
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(721638221)"))
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def main():
    parser = argparse.ArgumentParser(description="合同工作区管理")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("migrate", "relay", "worker", "index-worker", "queue-metrics", "recover-orphans", "initialize-vectors"):
        commands.add_parser(name)
    bootstrap = commands.add_parser("bootstrap", help="绑定已配置的 Keycloak 用户")
    bootstrap.add_argument("--subject", required=True)
    bootstrap.add_argument("--tenant", default="合同演示企业")
    bootstrap.add_argument("--department", default="合同管理部")
    bootstrap.add_argument("--user", default="合同管理员")
    backfill = commands.add_parser("backfill-vectors", help="按已发布版本补建向量")
    backfill.add_argument("--apply", action="store_true", help="执行补建。默认只列入候选统计")
    backfill.add_argument("--limit", type=int, default=20, help="单次最多选择的版本")
    backfill.add_argument("--version-id", type=UUID, action="append", default=[], help="指定版本，可重复传入")
    backfill.add_argument("--verify-existing", action="store_true", help="检查已登记向量是否仍完整可见，按需补建")
    originals = commands.add_parser("originals", help="逐版本校验两份原件，可显式补存或恢复缺失的本地副本")
    originals.add_argument("--mode", choices=("check", "backfill", "restore"), default="check")
    args = parser.parse_args()
    if args.command == "backfill-vectors" and args.limit < 1:
        parser.error("--limit 必须为正整数")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    if args.command == "queue-metrics":
        from ..observability.telemetry import run_queue_exporter
        run_queue_exporter(required_env("CONTRACT_AMQP_URL"), os.getenv("CONTRACT_QUEUE_NAME", "contract.documents"),
                           os.getenv("CONTRACT_INDEX_QUEUE", ""))
        return
    if args.command == "initialize-vectors":
        vectors = ContractVectors.from_environment(milvus_access="write")
        if vectors is None:
            parser.error("向量初始化需要 CONTRACT_VECTOR_MODE=milvus")
        # Initial DDL and cold HNSW loading can exceed the online read timeout.
        # This process has no serving traffic and exits after provisioning.
        vectors.vector_store.timeout = 90
        vectors.initialize()
        return
    engine = create_database_engine(database_url())
    try:
        if args.command == "migrate":
            upgrade(engine)
            return
        factory = create_session_factory(engine)
        if args.command == "bootstrap":
            with factory() as session:
                bootstrap_initial_tenant(session, tenant_name=args.tenant, department_name=args.department,
                                         user_name=args.user, external_subject=args.subject,
                                         company_knowledge_base_name="公司合同档案")
            return
        if args.command == "originals":
            objects = Originals.from_environment()
            if not objects:
                parser.error("原件存储尚未启用。")
            result = reconcile(factory, storage_root(), objects, args.mode)
            print(json.dumps(result))
            if result["errors"]:
                parser.exit(1, "部分原件未能核对，请检查。\n")
            return
        if args.command == "recover-orphans":
            print(recover_orphans(factory, storage_root()))
            return
        if args.command == "backfill-vectors":
            vectors = ContractVectors.from_environment(milvus_access="write")
            if vectors is None:
                parser.error("向量补建需要 CONTRACT_VECTOR_MODE=milvus")
            try:
                result = backfill_vectors(factory, vectors, apply=args.apply, limit=args.limit,
                                          version_ids=args.version_id, verify_existing=args.verify_existing)
            except Exception as error:  # noqa: BLE001 - 命令行边界只报告异常类型，避免打印凭据。
                logging.getLogger().error("contract_vector_backfill_failed error_type=%s", type(error).__name__)
                parser.exit(1, "向量补建失败。已成功的版本可从检查点继续。\n")
            print(json.dumps(asdict(result)))
            return
        broker_url = required_env("CONTRACT_AMQP_URL")
        queue = os.getenv("CONTRACT_QUEUE_NAME", "contract.documents")
        index_queue = os.getenv("CONTRACT_INDEX_QUEUE", "").strip()
        if index_queue and (index_queue == queue or index_queue == queue + ".dead" or queue == index_queue + ".dead"):
            parser.error("解析、索引及各自的死信队列须相互独立。")
        if args.command == "relay":
            run_relay(factory, broker_url, queue_name=queue, index_queue=index_queue)
        else:
            if args.command == "index-worker" and not index_queue:
                parser.error("独立索引 Worker 需设置 CONTRACT_INDEX_QUEUE。")
            role = "index" if args.command == "index-worker" else "parse" if index_queue else "both"
            vectors = None if role == "parse" else ContractVectors.from_environment(milvus_access="write")
            lease = int(os.getenv("CONTRACT_TASK_LEASE_SECONDS", "600"))
            if not 10 <= lease <= 7200:
                parser.error("租约范围为 10 至 7200 秒。")
            root = storage_root() if role != "index" else Path("/unused")
            objects = Originals.from_environment() if role != "index" else None
            worker = DocumentWorker(factory, root, vectors, role=role, lease_seconds=lease, objects=objects)
            from ..observability.telemetry import start_worker_model_metrics
            start_worker_model_metrics()
            run_consumer(worker, broker_url, queue_name=index_queue if role == "index" else queue)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
