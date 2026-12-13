import logging
import os
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from prometheus_client import start_http_server
from sqlalchemy import event


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import Settings  # noqa: E402
from backend.app.db.session import (  # noqa: E402
    create_database_engine,
    create_session_factory,
    verify_database_connection,
)
from backend.app.indexing.document_indexing_worker import (  # noqa: E402
    DocumentIndexingWorker,
)
from backend.app.monitoring.observability import event_message  # noqa: E402
from backend.app.monitoring.metrics import (  # noqa: E402
    record_cleaned_candidates,
    record_recovered_jobs,
)
from backend.app.indexing.worker_heartbeat_service import (  # noqa: E402
    WorkerHeartbeatService,
)
from backend.app.indexing.vector_sync_service import VectorSyncService
from backend.app.knowledge.retrieval.milvus_store import MilvusVectorStore
from backend.app.knowledge.retrieval.keyword_repository import verify_keyword_index  # noqa: E402
from backend.app.worker_routes import WorkerRoute, load_worker_routes  # noqa: E402


logger = logging.getLogger("backend.app.indexing_worker")


def _worker_id() -> str:
    configured = os.getenv(
        "INDEXING_WORKER_ID",
        "",
    ).strip()

    if configured:
        return configured

    return socket.gethostname()


def _heartbeat_loop(
    *,
    stop_event: Event,
    session_factories,
    worker_id: str,
    interval_seconds: float,
) -> None:
    while not stop_event.wait(interval_seconds):
        for session_factory in session_factories:
            try:
                with session_factory() as session:
                    WorkerHeartbeatService(session=session).heartbeat(worker_id=worker_id)
            except Exception as exc:
                logger.warning(event_message("indexing.worker.heartbeat_failed", worker_id=worker_id,
                                             error_type=type(exc).__name__))


def _enabled(name: str) -> bool:
    value = os.getenv(name, "true").strip().lower()
    if value not in {"true", "false"}:
        raise RuntimeError(f"{name} 必须为 true 或 false")
    return value == "true"


def _guard_routed_indexing_schema(engine, schema):
    def verify_connection(connection, _record):
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT ns.nspname FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
                    WHERE c.relkind IN ('r', 'p') AND c.oid IN (
                        pg_catalog.to_regclass('tenants'),
                        pg_catalog.to_regclass('knowledge_bases'),
                        pg_catalog.to_regclass('documents'),
                        pg_catalog.to_regclass('document_parents'),
                        pg_catalog.to_regclass('document_chunks'),
                        pg_catalog.to_regclass('document_indexing_jobs'),
                        pg_catalog.to_regclass('vector_sync_jobs')
                    )
                    GROUP BY ns.nspname
                    HAVING count(*) = 7
                """)
                actual = cursor.fetchone()
        finally:
            connection.rollback()
        if actual is None or (schema is not None and actual[0] != schema):
            raise RuntimeError("索引和向量同步任务表及文档表必须位于路由的同一 PostgreSQL schema")

    event.listen(engine, "connect", verify_connection)


@dataclass
class _IndexRouteRuntime:
    route: WorkerRoute
    vector_store: MilvusVectorStore
    last_recovery: float = float("-inf")
    last_vector_cleanup: float = float("-inf")

    def run_once(self, *, session, worker_id, recovery_interval, vector_sync_enabled, delete_enabled):
        scope_args = {} if self.route.scopes is None else {"scopes": self.route.scopes}
        worker = DocumentIndexingWorker(session=session, settings=self.route.settings, **scope_args)
        if monotonic() - self.last_recovery >= recovery_interval:
            recovered = worker.recover_stale_jobs()
            self.last_recovery = monotonic()
            if recovered:
                record_recovered_jobs(recovered)
                logger.warning(event_message("indexing.job.recovered", worker_id=worker_id,
                                             route=self.route.name, count=recovered))

            cleaned = worker.cleanup_expired_failed_candidates()
            if cleaned:
                record_cleaned_candidates(cleaned)
                logger.info(event_message("indexing.candidate.cleaned", worker_id=worker_id,
                                          route=self.route.name, count=cleaned))

            orphan_count = worker.cleanup_orphan_files()
            if orphan_count:
                logger.info(event_message("indexing.orphan.cleaned", worker_id=worker_id,
                                          route=self.route.name, count=orphan_count))

        processed = worker.run_once()
        if vector_sync_enabled:
            vector_sync = VectorSyncService(session, self.vector_store, **scope_args)
            processed = vector_sync.run_once(delete_enabled=delete_enabled) or processed
            if monotonic() - self.last_vector_cleanup >= 3600:
                self.last_vector_cleanup = monotonic()
                try:
                    vector_sync.cleanup_orphans()
                except Exception as exc:
                    session.rollback()
                    logger.warning("向量孤儿回收失败：route=%s error_type=%s", self.route.name, type(exc).__name__)
        return processed


def main() -> None:
    settings = Settings(milvus_access="write")
    vector_sync_enabled = _enabled("VECTOR_SYNC_ENABLED")
    delete_enabled = _enabled("VECTOR_SYNC_DELETE_ENABLED")
    routes = load_worker_routes(
        settings, milvus_access="write", require_database_url_file=not vector_sync_enabled,
    )
    routed = routes[0].scopes is not None
    if routed and vector_sync_enabled and not delete_enabled:
        raise RuntimeError("多工作区索引 Worker 必须在本进程处理全部向量同步，或以 VECTOR_SYNC_ENABLED=false 将全部同步交给 Go")
    logging.basicConfig(
        level=settings.log_level,
        format="%(message)s",
    )
    stop_event = Event()

    def request_stop(
        _signal_number,
        _frame,
    ) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)

    databases = dict.fromkeys([settings.database_url, *(route.settings.database_url for route in routes)])
    routed_schemas = {route.settings.database_url: route.queue_schema for route in routes} if routed else {}
    engines, session_factories = {}, {}
    for database_url in databases:
        engine = create_database_engine(database_url)
        if not vector_sync_enabled and database_url in routed_schemas:
            _guard_routed_indexing_schema(engine, routed_schemas[database_url])
        verify_database_connection(engine)
        verify_keyword_index(engine)
        engines[database_url] = engine
        session_factories[database_url] = create_session_factory(engine)
    runtimes = []
    for route in routes:
        vector_store = MilvusVectorStore(route.settings)
        vector_store.verify()
        runtimes.append(_IndexRouteRuntime(route, vector_store))
    metrics_server, metrics_thread = start_http_server(
        settings.indexing_worker_metrics_port,
        addr="0.0.0.0",
    )
    worker_id = _worker_id()
    heartbeat_interval = (
        settings.indexing_worker_heartbeat_seconds
    )
    poll_seconds = max(
        settings.indexing_worker_poll_seconds,
        0.1,
    )
    recovery_interval = max(
        min(
            settings.indexing_job_stale_after_seconds
            / 2,
            60,
        ),
        5,
    )
    for session_factory in session_factories.values():
        with session_factory() as session:
            WorkerHeartbeatService(session=session).register(worker_id=worker_id)

    heartbeat_thread = Thread(
        target=_heartbeat_loop,
        kwargs={
            "stop_event": stop_event,
            "session_factories": tuple(session_factories.values()),
            "worker_id": worker_id,
            "interval_seconds": heartbeat_interval,
        },
        name="indexing-worker-heartbeat",
        daemon=True,
    )
    heartbeat_thread.start()

    logger.info(
        event_message(
            "indexing.worker.started",
            worker_id=worker_id,
            vector_sync_enabled=vector_sync_enabled,
            vector_sync_delete_enabled=vector_sync_enabled and delete_enabled,
            routes=len(runtimes),
            heartbeat_seconds=heartbeat_interval,
            metrics_port=(
                settings.indexing_worker_metrics_port
            ),
        )
    )

    try:
        while not stop_event.is_set():
            processed = False
            for runtime in runtimes:
                if stop_event.is_set():
                    break
                try:
                    with session_factories[runtime.route.settings.database_url]() as session:
                        processed = runtime.run_once(
                            session=session, worker_id=worker_id, recovery_interval=recovery_interval,
                            vector_sync_enabled=vector_sync_enabled, delete_enabled=delete_enabled,
                        ) or processed
                except Exception as exc:
                    if not routed:
                        raise
                    logger.warning("索引 Worker 处理失败：route=%s error_type=%s", runtime.route.name, type(exc).__name__)
            if not processed:
                stop_event.wait(poll_seconds)

    finally:
        stop_event.set()
        heartbeat_thread.join(
            timeout=heartbeat_interval + 5
        )
        metrics_server.shutdown()
        metrics_server.server_close()
        metrics_thread.join(timeout=5)

        for session_factory in session_factories.values():
            try:
                with session_factory() as session:
                    WorkerHeartbeatService(session=session).mark_stopped(worker_id=worker_id)
            except Exception as exc:
                logger.warning(event_message("indexing.worker.stop_failed", worker_id=worker_id,
                                             error_type=type(exc).__name__))
        for engine in engines.values():
            engine.dispose()
        logger.info(
            event_message(
                "indexing.worker.stopped",
                worker_id=worker_id,
            )
        )


if __name__ == "__main__":
    main()
