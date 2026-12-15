import hashlib
import json
import os
import time
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from langchain_core.documents import Document
from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.app.db.contracts import (
    Contract,
    ContractBase,
    ContractChunk,
    ContractOutbox,
    ContractStageRun,
    ContractTask,
    ContractVersion,
    utcnow,
)
from backend.app.db.models import KnowledgeBase, Tenant
from backend.app.db.session import create_session_factory
from backend.app.workers.broker import (
    _configure_queues,
    _connect,
    _publish_event,
    handle_delivery,
    publish_next,
)
from backend.app.workers.worker import DocumentWorker, RejectedDocument, parse_contract_pdf, retry_task


@pytest.fixture
def contract_db(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'contracts.sqlite').as_posix()}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    ContractBase.metadata.create_all(engine)
    sessions = create_session_factory(engine)
    yield sessions, seed_contract(sessions), tmp_path
    engine.dispose()


def seed_contract(sessions):
    with sessions.begin() as session:
        tenant = Tenant(name="合同测试租户")
        session.add(tenant)
        session.flush()
        library = KnowledgeBase(tenant_id=tenant.id, name="合同库")
        session.add(library)
        session.flush()
        contract = Contract(
            tenant_id=tenant.id, knowledge_base_id=library.id,
            number="V1-TEST", title="采购合同", kind="采购",
        )
        session.add(contract)
        session.flush()
        return contract.id


def queue_version(contract_db, number, *, attempt_limit=3, payload=None):
    sessions, contract_id, directory = contract_db
    if payload is None:
        payload = f"synthetic version {number}".encode()
    key = f"{uuid4().hex}.pdf"
    (directory / key).write_bytes(payload)
    with sessions.begin() as session:
        contract = session.get(Contract, contract_id)
        contract.latest_version_no = max(number, contract.latest_version_no)
        version = ContractVersion(
            contract_id=contract.id, tenant_id=contract.tenant_id,
            knowledge_base_id=contract.knowledge_base_id, number=number,
            filename="sample.pdf", object_key=key, size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        session.add(version)
        session.flush()
        task = ContractTask(version_id=version.id, attempt_limit=attempt_limit)
        session.add(task)
        session.flush()
        session.add(ContractOutbox(task_id=task.id))
        return task.id, version.id


def example_parse(_path):
    return [Document(page_content="付款：验收后 30 日内结清。", metadata={"page": 2})]


def test_real_pdf_parser_retains_page_locator_and_rejects_scans():
    fixtures = Path(__file__).parent / "fixtures" / "pdfs"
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


@pytest.fixture
def contract_postgres(tmp_path):
    url = os.environ.get("CONTRACT_TEST_DATABASE_URL")
    if not url or not os.environ.get("CONTRACT_TEST_AMQP_URL"):
        pytest.skip("Set CONTRACT_TEST_DATABASE_URL and CONTRACT_TEST_AMQP_URL for the broker test")
    if make_url(url).get_backend_name() != "postgresql":
        pytest.fail("CONTRACT_TEST_DATABASE_URL must use PostgreSQL")
    schema = f"contract_test_{uuid4().hex}"
    admin = create_engine(url)
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema}"})
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    try:
        ContractBase.metadata.create_all(engine)
        sessions = create_session_factory(engine)
        yield sessions, seed_contract(sessions), tmp_path
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def wait_delivery(channel, queue):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        method, _, body = channel.basic_get(queue=queue, auto_ack=False)
        if method is not None:
            return method, body
        time.sleep(0.05)
    pytest.fail(f"No message arrived in the ephemeral test queue {queue}")


@pytest.mark.integration
def test_postgresql_rabbitmq_republish_and_unacked_delivery(contract_postgres):
    import pika

    sessions, contract_id, directory = contract_postgres
    url = os.environ["CONTRACT_TEST_AMQP_URL"]
    queue = f"contract.test.{uuid4().hex}"
    document = Path(__file__).parent / "fixtures" / "pdfs" / "structured_policy.pdf"
    task_id, version_id = queue_version(contract_postgres, 1, payload=document.read_bytes())
    worker = DocumentWorker(sessions, directory)

    with _connect(pika, url) as publishing_connection:
        channel = publishing_connection.channel()
        dead = _configure_queues(channel, queue)
        channel.confirm_delivery()

        def publish(event):
            _publish_event(pika, channel, queue, dead, event)

        try:
            channel.queue_delete(queue=queue)
            with pytest.raises(pika.exceptions.UnroutableError):
                publish_next(sessions, publish)
            with sessions() as session:
                assert session.scalar(select(ContractOutbox.published_at)) is None

            _configure_queues(channel, queue)
            assert publish_next(sessions, publish)
            assert not publish_next(sessions, publish)

            # Disconnect after durable work and before the delivery is acknowledged.
            with _connect(pika, url) as worker_connection:
                worker_channel = worker_connection.channel()
                _, body = wait_delivery(worker_channel, queue)
                assert UUID(json.loads(body)["task_id"]) == task_id
                assert worker.run(task_id) == "succeeded"

            with _connect(pika, url) as worker_connection:
                worker_channel = worker_connection.channel()
                delivery, body = wait_delivery(worker_channel, queue)
                assert delivery.redelivered
                handle_delivery(worker_channel, delivery.delivery_tag, body, worker.run)
            assert channel.basic_get(queue=queue)[0] is None

            with sessions() as session:
                task = session.get(ContractTask, task_id)
                assert task.status == "succeeded" and task.attempts == 1
                assert session.get(Contract, contract_id).current_version_id == version_id

            channel.basic_publish(exchange="", routing_key=queue, body=b"poison", mandatory=True)
            delivery, body = wait_delivery(channel, queue)
            handle_delivery(channel, delivery.delivery_tag, body, worker.run)
            dead_delivery, dead_body = wait_delivery(channel, dead)
            assert dead_body == b"poison"
            channel.basic_ack(delivery_tag=dead_delivery.delivery_tag)
        finally:
            channel.queue_delete(queue=queue)
            channel.queue_delete(queue=dead)


def test_separate_workers_handoff_survives_duplicates_and_does_not_publish_early(contract_db):
    sessions, record_id, directory = contract_db
    task_id, version_id = queue_version(contract_db, 1)
    parse = DocumentWorker(sessions, directory, role="parse", parser=example_parse)
    index = DocumentWorker(sessions, directory, role="index", parser=lambda _: pytest.fail("reparsed"))
    stages = []
    def event(row):
        stages.append(row.delivery_stage)
    assert index.run(task_id) == "rerouted"
    assert publish_next(sessions, event)
    assert parse.run(task_id) == "handoff"
    assert parse.run(task_id) == "rerouted"
    with sessions() as db:
        assert db.get(Contract, record_id).current_version_id is None
        assert db.get(ContractTask, task_id).stage == "index"
        assert db.get(ContractVersion, version_id).state == "pending"
    assert publish_next(sessions, event) and stages == ["parse", "index"]
    assert not publish_next(sessions, event)
    assert index.run(task_id) == "succeeded"
    assert parse.run(task_id) == index.run(task_id) == "skipped"
    with sessions() as db:
        assert db.get(ContractTask, task_id).attempts == 2
        assert db.get(Contract, record_id).current_version_id == version_id
