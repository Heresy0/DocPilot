import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from backend.app.db.contracts import (
    Contract,
    ContractChunk,
    ContractOutbox,
    ContractStageRun,
    ContractTask,
    ContractVersion,
    utcnow,
)
from backend.app.workers.broker import (
    handle_delivery,
    publish_next,
)
from backend.app.workers.worker import DocumentWorker, RejectedDocument, parse_contract_pdf, retry_task
from backend.tests.paths import FIXTURES
from backend.tests.support.worker import example_parse, queue_version


def test_real_pdf_parser_retains_page_locator_and_rejects_scans():
    fixtures = FIXTURES / "pdfs"
    documents = parse_contract_pdf(fixtures / "structured_policy.pdf")
    assert documents and len({document.metadata['page'] for document in documents}) >= 2
    assert all(document.metadata["page"] > 0 for document in documents)
    with pytest.raises(RejectedDocument, match="OCR"):
        parse_contract_pdf(fixtures / "scanned_notice.pdf")


def test_outbox_remains_pending_when_publish_is_unconfirmed(contract_db):
    sessions, _, _ = contract_db
    task_id, _ = queue_version(contract_db, 1)

    def reject(_):
        raise ConnectionError("confirmation lost")

    with pytest.raises(ConnectionError):
        publish_next(sessions, reject)
    delivered = []
    assert publish_next(sessions, lambda row: delivered.append(row.task_id))
    assert delivered == [task_id]
    assert not publish_next(sessions, lambda row: pytest.fail("event published twice"))


def test_delivery_before_task_is_due_does_not_consume_its_publication(contract_db):
    sessions, contract_id, directory = contract_db
    task_id, version_id = queue_version(contract_db, 1)
    with sessions.begin() as session:
        session.get(ContractTask, task_id).available_at = utcnow() + timedelta(minutes=1)

    parsed = []

    def parser(path):
        parsed.append(path)
        return example_parse(path)

    worker = DocumentWorker(sessions, directory, parser=parser)
    assert worker.run(task_id) == "deferred"
    assert not parsed
    with sessions.begin() as session:
        task = session.get(ContractTask, task_id)
        assert (task.status, task.stage, task.attempts) == ("queued", "parse", 0)
        assert session.get(Contract, contract_id).current_version_id is None
        task.available_at = utcnow() - timedelta(seconds=1)

    assert worker.run(task_id) == "succeeded"
    assert worker.run(task_id) == "skipped"
    assert len(parsed) == 1
    with sessions() as session:
        task = session.get(ContractTask, task_id)
        assert task.status == "succeeded" and task.attempts == 1
        assert session.get(Contract, contract_id).current_version_id == version_id


def test_failed_vector_write_reuses_parse_and_duplicate_delivery_is_safe(contract_db):
    sessions, contract_id, directory = contract_db
    task_id, version_id = queue_version(contract_db, 1)
    parsed = []

    def parser(path):
        parsed.append(path)
        return example_parse(path)

    class FailOnce:
        calls = []

        def index(self, version, chunks):
            self.calls.append((version.id, [chunk.id for chunk in chunks]))
            if len(self.calls) == 1:
                raise TimeoutError("provider")
            return "a" * 64

    index = FailOnce()
    worker = DocumentWorker(sessions, directory, index, parser=parser, retry_delay_seconds=0)
    assert worker.run(task_id) == "queued"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id is None
        assert session.get(ContractVersion, version_id).vector_index_fingerprint is None
        assert session.get(ContractTask, task_id).stage == "index"
        assert session.scalar(select(func.count()).select_from(ContractOutbox)) == 2
    assert worker.run(task_id) == "succeeded"
    assert worker.run(task_id) == "skipped"
    assert len(parsed) == 1
    assert index.calls[0] == index.calls[1]
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == version_id
        assert session.get(ContractVersion, version_id).vector_index_fingerprint == "a" * 64
        assert session.get(ContractVersion, version_id).vector_indexed_at is not None
        assert session.scalar(select(ContractChunk.page)) == 2
        assert session.scalars(select(ContractStageRun.status).order_by(
            ContractStageRun.attempt, ContractStageRun.stage.desc(),
        )).all() == ["succeeded", "failed", "succeeded"]


def test_newer_version_cannot_be_rolled_back_and_permanent_failures_are_dead_lettered(contract_db):
    sessions, contract_id, directory = contract_db
    older_task, older_id = queue_version(contract_db, 1)
    newer_task, newer_id = queue_version(contract_db, 2)
    failed_task, failed_id = queue_version(contract_db, 3)
    worker = DocumentWorker(sessions, directory, parser=example_parse)
    assert worker.run(newer_task) == "succeeded"
    assert worker.run(older_task) == "succeeded"

    def reject(_path):
        raise RejectedDocument("请提供文本 PDF")

    assert DocumentWorker(sessions, directory, parser=reject).run(failed_task) == "failed"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == newer_id
        assert session.get(ContractVersion, older_id).state == "ready"
        assert session.get(ContractVersion, failed_id).state == "failed"
        assert session.scalar(select(ContractOutbox).where(
            ContractOutbox.task_id == failed_task, ContractOutbox.kind == "failed",
        ))
    with sessions() as stale_session:
        stale_task = stale_session.get(ContractTask, failed_task)
        assert stale_task.status == "failed"
        with sessions.begin() as session:
            assert retry_task(session, failed_task)
        assert not retry_task(stale_session, failed_task)
    assert worker.run(failed_task) == "succeeded"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == failed_id
        assert session.get(ContractTask, failed_task).attempts == 2


def test_lease_recovery_fences_the_previous_worker(contract_db):
    sessions, contract_id, directory = contract_db
    task_id, version_id = queue_version(contract_db, 1)

    class ExpiredDuringIndex:
        def index(self, _version, _chunks):
            with sessions.begin() as session:
                session.execute(update(ContractTask).where(ContractTask.id == task_id).values(
                    lease_until=utcnow() - timedelta(seconds=1),
                ))
            assert worker.recover_expired() == 1
            return "a" * 64

    worker = DocumentWorker(sessions, directory, ExpiredDuringIndex(),
                            parser=example_parse, retry_delay_seconds=0)
    assert worker.run(task_id) == "skipped"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id is None
        assert session.get(ContractTask, task_id).status == "queued"
        assert session.get(ContractVersion, version_id).vector_index_fingerprint is None
    assert DocumentWorker(sessions, directory, parser=example_parse).run(task_id) == "succeeded"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == version_id


def test_broker_ack_follows_task_outcome_and_bad_messages_are_rejected():
    calls = []

    class Channel:
        def basic_reject(self, **kwargs):
            calls.append(("reject", kwargs))

        def basic_ack(self, **kwargs):
            calls.append(("ack", kwargs))

        def basic_nack(self, **kwargs):
            calls.append(("nack", kwargs))

    channel = Channel()
    task_id = uuid4()
    body = json.dumps({"task_id": str(task_id), "kind": "index"}).encode()
    handle_delivery(channel, 1, body, lambda task: calls.append(("run", task)))
    handle_delivery(channel, 2, b"invalid", lambda _: pytest.fail("invalid task reached worker"))
    assert handle_delivery(channel, 3, body, lambda _: "deferred") is True
    assert calls == [
        ("run", task_id), ("ack", {"delivery_tag": 1}),
        ("reject", {"delivery_tag": 2, "requeue": False}),
        ("nack", {"delivery_tag": 3, "requeue": True}),
    ]

    def fail(_):
        raise ConnectionError("database unavailable")

    with pytest.raises(ConnectionError):
        handle_delivery(channel, 4, body, fail)
    assert len(calls) == 4
