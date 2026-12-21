import json
import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from ..db.contracts import ContractOutbox, ContractTask, utcnow
from .outbox import DocumentWritesPaused

logger = logging.getLogger(__name__)


def publish_next(session_factory, publish: Callable[[ContractOutbox], None]) -> bool:
    """Leave the event pending unless confirmed publishing and the SQL commit succeed."""
    with session_factory.begin() as session:
        # A hand-off waits for any in-flight publisher to release this shared
        # row lock. Databases predating the import migration remain compatible.
        if (
            session.get_bind().dialect.name == "postgresql"
            and session.scalar(
                text(
                    "SELECT to_regclass('contract_outbox') = to_regclass('public.contract_outbox') "
                    "AND to_regprocedure('uploads.flow_gate()') IS NOT NULL"
                )
            )
            and session.scalar(text("SELECT document_owner FROM uploads.flow_gate()"))
            != "python"
        ):
            return False
        event = session.scalar(select(ContractOutbox).where(
            ContractOutbox.published_at.is_(None), ContractOutbox.available_at <= utcnow(),
        ).order_by(ContractOutbox.available_at, ContractOutbox.id).limit(1).with_for_update(skip_locked=True))
        if event is None:
            return False
        # Route using the durable stage, so old unsent index events need no data migration.
        event.delivery_stage = session.scalar(select(ContractTask.stage).where(ContractTask.id == event.task_id))
        publish(event)
        event.published_at = utcnow()
        return True


def _connect(pika, broker_url):
    parameters = pika.URLParameters(broker_url)
    parameters.socket_timeout = 5
    parameters.stack_timeout = 10
    parameters.heartbeat = 30
    parameters.blocked_connection_timeout = 20
    return pika.BlockingConnection(parameters)


def _configure_queues(channel, queue_name):
    dead_queue = f"{queue_name}.dead"
    channel.queue_declare(queue=dead_queue, durable=True)
    channel.queue_declare(queue=queue_name, durable=True, arguments={
        "x-dead-letter-exchange": "", "x-dead-letter-routing-key": dead_queue,
    })
    return dead_queue


def _publish_event(pika, channel, queue_name, dead_queue, event):
    channel.basic_publish(
        exchange="", routing_key=dead_queue if event.kind == "failed" else queue_name,
        body=json.dumps({"task_id": str(event.task_id), "kind": event.kind}),
        mandatory=True, properties=pika.BasicProperties(
            content_type="application/json", delivery_mode=2, message_id=str(event.id),
        ),
    )


def document_route(stage, queue_name, index_queue):
    return index_queue if index_queue and stage == "index" else queue_name


def run_relay(session_factory, broker_url, *, queue_name="contract.documents", index_queue=None, poll_seconds=1):
    import pika
    from pika.exceptions import AMQPError

    while True:
        try:
            with _connect(pika, broker_url) as connection:
                channel = connection.channel()
                dead_queue = _configure_queues(channel, queue_name)
                index_dead = _configure_queues(channel, index_queue) if index_queue else None
                channel.confirm_delivery()

                def publish(event, channel=channel, index_dead=index_dead, dead_queue=dead_queue):
                    if index_queue and document_route(event.delivery_stage, queue_name, index_queue) == index_queue:
                        _publish_event(pika, channel, index_queue, index_dead, event)
                    else:
                        _publish_event(pika, channel, queue_name, dead_queue, event)

                while True:
                    if not publish_next(session_factory, publish):
                        connection.process_data_events(time_limit=poll_seconds)
        except (AMQPError, OSError, OperationalError) as error:
            logger.warning("contract_outbox_disconnected error_type=%s", type(error).__name__)
            time.sleep(poll_seconds)


def handle_delivery(channel, delivery_tag: int, body: bytes, run) -> bool:
    """Acknowledge completed deliveries and indicate when a queued task was deferred."""
    try:
        if len(body) > 1024:
            raise ValueError("Oversized task message")
        message = json.loads(body)
        if not isinstance(message, dict) or message.get("kind") != "index":
            raise ValueError("Unexpected task message")
        task_id = UUID(message["task_id"])
    except (UnicodeError, ValueError, TypeError, AttributeError, KeyError):
        channel.basic_reject(delivery_tag=delivery_tag, requeue=False)
        return False
    if run(task_id) == "deferred":
        channel.basic_nack(delivery_tag=delivery_tag, requeue=True)
        return True
    channel.basic_ack(delivery_tag=delivery_tag)
    return False


def run_consumer(worker, broker_url, *, queue_name="contract.documents", poll_seconds=1):
    import pika
    from pika.exceptions import AMQPError

    while True:
        try:
            with _connect(pika, broker_url) as connection, ThreadPoolExecutor(max_workers=1) as executor:
                channel = connection.channel()
                _configure_queues(channel, queue_name)

                def run_with_heartbeat(task_id):
                    future = executor.submit(worker.run, task_id)
                    while not future.done():
                        connection.process_data_events(time_limit=0.25)
                    return future.result()

                recovery_due = 0
                while True:
                    now = time.monotonic()
                    if now >= recovery_due:
                        worker.recover_expired()
                        recovery_due = now + 5
                    method, _, body = channel.basic_get(queue=queue_name, auto_ack=False)
                    if method is None:
                        connection.process_data_events(time_limit=poll_seconds)
                    elif handle_delivery(channel, method.delivery_tag, body, run_with_heartbeat):
                        connection.sleep(poll_seconds)
        except DocumentWritesPaused:
            # Closing a channel returns its unacked delivery to the broker.
            logger.warning("contract_event_writes_paused")
            time.sleep(poll_seconds)
        except (AMQPError, OSError, OperationalError) as error:
            logger.warning("contract_queue_disconnected error_type=%s", type(error).__name__)
            time.sleep(poll_seconds)
