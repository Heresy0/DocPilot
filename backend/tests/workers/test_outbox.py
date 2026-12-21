"""Producer compatibility and recovery semantics without an external broker."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from backend.app.db.contracts import ContractOutbox, ContractTask, utcnow
from backend.app.main import TaskMetrics
from backend.app.workers import outbox
from backend.app.workers.worker import DocumentWorker
from backend.tests.support.worker import queue_version


def test_recovery_and_misroute_share_future_pending_event(contract_db):
    factory, _, directory = contract_db
    task, _ = queue_version(contract_db, 1)
    with factory.begin() as session:
        event = session.scalar(select(ContractOutbox))
        event.available_at = utcnow() + timedelta(minutes=2)
        first = event.id
        assert outbox.pending(session, task)
    worker = DocumentWorker(factory, directory)
    assert worker._claim(task)
    with factory.begin() as session:
        session.get(ContractTask, task).lease_until = utcnow() - timedelta(minutes=1)
    assert worker.recover_expired() == 1
    assert worker.recover_expired() == 0
    assert DocumentWorker(factory, directory, role="index").run(task) == "rerouted"
    with factory() as session:
        assert list(session.scalars(select(ContractOutbox.id))) == [first]
        assert outbox.backlog(session) == [
            ("contract_outbox", "document", "due", 0, 0.0)
        ]


def test_later_retry_is_independent_and_rollback_leaves_no_event(contract_db):
    factory, _, _ = contract_db
    task, _ = queue_version(contract_db, 1)
    with factory.begin() as session:
        session.scalar(select(ContractOutbox)).published_at = utcnow()
        outbox.enqueue(session, task, kind="failed")
        assert not outbox.pending(session, task)
    with factory() as session:
        abandoned = outbox.enqueue(session, task)
        assert outbox.pending(session, task)
        session.rollback()
    with factory.begin() as session:
        assert not outbox.pending(session, task)
        new = outbox.enqueue(session, task)
    with factory() as session:
        assert not session.get(ContractOutbox, abandoned)
        assert session.get(ContractOutbox, new).task_id == task
        assert outbox.pending(session, task)


@pytest.mark.parametrize("code", ["55000", "23505"])
def test_shared_write_error_never_falls_back_to_old_table(code):
    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.return_value = True
    session.execute.side_effect = DBAPIError(
        "redacted", {}, SimpleNamespace(sqlstate=code)
    )
    expected = outbox.DocumentWritesPaused if code == "55000" else DBAPIError
    with pytest.raises(expected):
        outbox.enqueue(session, uuid4())
    session.execute.assert_called_once()
    session.flush.assert_called_once()
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_due_metric_includes_both_stores_and_excludes_delayed_and_quarantine(
    contract_db, monkeypatch
):
    factory, _, _ = contract_db
    counts = [
        ("contract_outbox", "document", "due", 1),
        ("outbox_events", "document", "leased", 2),
        ("outbox_events", "document", "expired", 3),
        ("outbox_events", "document", "isolated", 4),
        ("outbox_events", "document", "delayed", 5),
        ("outbox_events", "single", "due", 6),
        ("uploads.outbox", "batch", "due", 7),
    ]
    monkeypatch.setattr(
        "backend.app.main.backlog", lambda session: [(*row, 42.0) for row in counts]
    )
    metrics = {m.name: m.samples for m in TaskMetrics(factory).collect()}
    assert metrics["contract_outbox_due"][0].value == 6
    assert [r.value for r in metrics["contract_event_oldest_seconds"]] == [42.0] * 5
    assert [
        (r.labels["source"], r.labels["kind"], r.labels["state"], r.value)
        for r in metrics["contract_event_backlog"]
    ] == counts
