from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from scripts import run_indexing_worker
from backend.app.worker_routes import WorkerRoute


@pytest.mark.parametrize(
    ("sync_setting", "delete_setting", "expected_delete"),
    [
        (None, None, True),
        (None, "false", False),
        ("false", "true", None),
        ("false", "false", None),
    ],
)
def test_indexing_worker_handoff(monkeypatch, sync_setting, delete_setting, expected_delete):
    monkeypatch.delenv("WORKER_ROUTES_FILE", raising=False)
    for name, value in (
        ("VECTOR_SYNC_ENABLED", sync_setting),
        ("VECTOR_SYNC_DELETE_ENABLED", delete_setting),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    stop = Event()
    settings = SimpleNamespace(
        database_url="unused",
        log_level="INFO",
        indexing_worker_metrics_port=0,
        indexing_worker_heartbeat_seconds=1,
        indexing_worker_poll_seconds=0.1,
        indexing_job_stale_after_seconds=10,
    )
    indexing = Mock()
    indexing.recover_stale_jobs.return_value = 0
    indexing.cleanup_expired_failed_candidates.return_value = 0
    indexing.cleanup_orphan_files.return_value = 0
    indexing.run_once.side_effect = stop.set
    vector_sync = Mock()
    create_vector_sync = Mock(return_value=vector_sync)
    for name, replacement in {
        "Settings": Mock(return_value=settings),
        "Event": Mock(return_value=stop),
        "Thread": Mock(),
        "signal": Mock(),
        "create_database_engine": Mock(),
        "create_session_factory": Mock(return_value=lambda: nullcontext(Mock())),
        "verify_database_connection": Mock(),
        "verify_keyword_index": Mock(),
        "MilvusVectorStore": Mock(),
        "start_http_server": Mock(return_value=(Mock(), Mock())),
        "WorkerHeartbeatService": Mock(),
        "DocumentIndexingWorker": Mock(return_value=indexing),
        "VectorSyncService": create_vector_sync,
    }.items():
        monkeypatch.setattr(run_indexing_worker, name, replacement)

    run_indexing_worker.main()

    indexing.run_once.assert_called_once_with()
    indexing.cleanup_orphan_files.assert_called_once_with()
    if expected_delete is None:
        create_vector_sync.assert_not_called()
    else:
        create_vector_sync.assert_called_once()
        vector_sync.run_once.assert_called_once_with(delete_enabled=expected_delete)
        vector_sync.cleanup_orphans.assert_called_once_with()


@pytest.mark.parametrize(("mode", "first_route_fails"), [("python", False), ("go", False), ("go", True)])
def test_indexing_routes_use_matching_database_sessions(monkeypatch, mode, first_route_fails):
    stop = Event()
    base = SimpleNamespace(database_url="base", log_level="INFO", indexing_worker_metrics_port=0,
                           indexing_worker_heartbeat_seconds=1, indexing_worker_poll_seconds=0.1,
                           indexing_job_stale_after_seconds=10)
    erp = SimpleNamespace(database_url="erp")
    a, b = frozenset({(uuid4(), uuid4())}), frozenset({(uuid4(), uuid4())})
    routes = (WorkerRoute("knowledge", base, a, queue_schema="knowledge"),
              WorkerRoute("erp", erp, b, queue_schema="erp"))
    sessions = {name: Mock() for name in ("base", "erp")}
    indexer = Mock()
    indexer.recover_stale_jobs.return_value = 0
    indexer.cleanup_expired_failed_candidates.return_value = 0
    indexer.cleanup_orphan_files.return_value = 0
    indexer.run_once.return_value = False

    def make_indexer(**kwargs):
        if kwargs["session"] is sessions["erp"]:
            indexer.run_once.side_effect = stop.set
        elif first_route_fails:
            indexer.run_once.side_effect = RuntimeError("first database failure")
        return indexer

    vector_sync = Mock()
    vector_sync.run_once.return_value = False
    replacements = {
        "Settings": Mock(return_value=base),
        "load_worker_routes": Mock(return_value=routes),
        "Event": Mock(return_value=stop),
        "Thread": Mock(),
        "signal": Mock(),
        "create_database_engine": Mock(side_effect=lambda url: SimpleNamespace(name=url, dispose=Mock())),
        "create_session_factory": Mock(side_effect=lambda engine: lambda: nullcontext(sessions[engine.name])),
        "verify_database_connection": Mock(),
        "verify_keyword_index": Mock(),
        "_guard_routed_indexing_schema": Mock(),
        "MilvusVectorStore": Mock(),
        "start_http_server": Mock(return_value=(Mock(), Mock())),
        "WorkerHeartbeatService": Mock(),
        "DocumentIndexingWorker": Mock(side_effect=make_indexer),
        "VectorSyncService": Mock(return_value=vector_sync),
    }
    for name, replacement in replacements.items():
        monkeypatch.setattr(run_indexing_worker, name, replacement)
    monkeypatch.setenv("VECTOR_SYNC_ENABLED", "true" if mode == "python" else "false")
    monkeypatch.setenv("VECTOR_SYNC_DELETE_ENABLED", "true")
    run_indexing_worker.main()
    replacements["load_worker_routes"].assert_called_once_with(
        base, milvus_access="write", require_database_url_file=mode == "go",
    )
    claims = replacements["DocumentIndexingWorker"].call_args_list
    assert [item.kwargs["session"] for item in claims] == [sessions["base"], sessions["erp"]]
    assert [item.kwargs["scopes"] for item in claims] == [a, b]
    assert indexer.cleanup_orphan_files.call_count == 2
    if mode == "go":
        replacements["VectorSyncService"].assert_not_called()
        assert [(call.args[0].name, call.args[1]) for call in replacements["_guard_routed_indexing_schema"].call_args_list] == [
            ("base", "knowledge"), ("erp", "erp"),
        ]
    else:
        assert [item.args[0] for item in replacements["VectorSyncService"].call_args_list] == [sessions["base"], sessions["erp"]]
        assert vector_sync.cleanup_orphans.call_count == 2
        replacements["_guard_routed_indexing_schema"].assert_not_called()


def test_routed_mode_rejects_splitting_delete_between_workers(monkeypatch):
    settings = SimpleNamespace()
    route = WorkerRoute("knowledge", settings, frozenset({(uuid4(), uuid4())}))
    monkeypatch.setattr(run_indexing_worker, "Settings", lambda **_: settings)
    monkeypatch.setattr(run_indexing_worker, "load_worker_routes", lambda *_, **__: (route,))
    engine = Mock()
    monkeypatch.setattr(run_indexing_worker, "create_database_engine", engine)
    monkeypatch.setenv("VECTOR_SYNC_ENABLED", "true")
    monkeypatch.setenv("VECTOR_SYNC_DELETE_ENABLED", "false")

    with pytest.raises(RuntimeError, match="VECTOR_SYNC_ENABLED=false"):
        run_indexing_worker.main()

    engine.assert_not_called()


def test_routed_indexing_schema_guard_also_checks_replacement_connections(monkeypatch):
    listen = Mock()
    monkeypatch.setattr(run_indexing_worker.event, "listen", listen)
    engine = object()
    run_indexing_worker._guard_routed_indexing_schema(engine, "workspace")
    target, event, guard = listen.call_args.args
    assert target is engine and event == "connect"

    for actual in (("workspace",), ("public",), None):
        cursor = Mock()
        cursor.fetchone.return_value = actual
        connection = Mock()
        connection.cursor.return_value = nullcontext(cursor)
        if actual == ("workspace",):
            guard(connection, None)
        else:
            with pytest.raises(RuntimeError, match="必须位于路由的同一 PostgreSQL schema"):
                guard(connection, None)
        cursor.execute.assert_called_once()
        connection.rollback.assert_called_once_with()
