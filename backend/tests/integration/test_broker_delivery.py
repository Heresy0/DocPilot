import json
import os
import time
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.app.db.contracts import (
    Contract,
    ContractBase,
    ContractOutbox,
    ContractTask,
    ContractVersion,
)
from backend.app.db.session import create_session_factory
from backend.app.workers.broker import (
    _configure_queues,
    _connect,
    _publish_event,
    handle_delivery,
    publish_next,
)
from backend.app.workers.worker import DocumentWorker
from backend.tests.paths import FIXTURES
from backend.tests.support.worker import example_parse, queue_version, seed_contract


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
    document = FIXTURES / "pdfs" / "structured_policy.pdf"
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
