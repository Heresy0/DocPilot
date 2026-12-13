"""Execute explicitly queued quality evaluations with bounded model calls."""
import argparse
from contextlib import ExitStack
import logging
from pathlib import Path
import signal
import sys
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import Settings
from backend.app.db.session import create_database_engine, create_session_factory
from backend.app.knowledge.answer_service import AnswerService
from backend.app.knowledge.retrieval_service import RetrievalService
from backend.app.knowledge.retrieval.milvus_store import MilvusVectorStore
from backend.app.quality.evaluation_worker import QualityEvaluationWorker
from backend.app.worker_routes import load_worker_routes


def build_answer_service(settings):
    vectors = MilvusVectorStore(settings)
    vectors.verify()
    retrieval = RetrievalService(settings=settings, vector_store=vectors)
    return AnswerService(settings=settings, retrieval_service=retrieval)


def build_workers(settings, routes, resources, *, allow_model_calls):
    if len(routes) == 1 and routes[0].scopes is None:
        database_routes = {settings.database_url: []}
    else:
        database_routes = {}
        for route in routes:
            database_routes.setdefault(route.settings.database_url, []).append(route)

    workers = []
    for database_url, assigned in database_routes.items():
        engine = create_database_engine(database_url)
        resources.callback(engine.dispose)
        if assigned:
            worker_settings, answer = assigned[0].settings, None
            routed_answers = tuple((route, build_answer_service(route.settings)) for route in assigned)
        else:
            worker_settings, answer = settings, build_answer_service(settings)
            routed_answers = ()
        worker = QualityEvaluationWorker(
            create_session_factory(engine), worker_settings, answer,
            allow_model_calls=allow_model_calls, routes=routed_answers,
        )
        names = ", ".join(route.name for route in assigned) or "default"
        workers.append((names, worker))
    return workers


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="process up to one job per configured queue")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--allow-model-calls", action="store_true")
    mode.add_argument("--zero-model-calls", action="store_true")
    args = parser.parse_args(argv)
    settings, stopped = Settings(), Event()
    logging.basicConfig(level=settings.log_level, format="%(message)s")
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    if hasattr(signal, "SIGTERM"): signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    routes = load_worker_routes(settings, milvus_access="read")
    with ExitStack() as resources:
        workers = build_workers(settings, routes, resources, allow_model_calls=args.allow_model_calls)
        while not stopped.is_set():
            failed = False
            for names, worker in workers:
                if stopped.is_set():
                    break
                try:
                    worker.run_once()
                except SQLAlchemyError as exc:
                    if len(workers) == 1:
                        raise
                    logging.warning("质量 Worker 队列暂不可用（%s，%s）", names, type(exc).__name__)
                    failed = True
            if args.once:
                return int(failed)
            stopped.wait(2)
    return 0


if __name__ == "__main__": raise SystemExit(main())
