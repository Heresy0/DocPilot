"""One event per write, in the caller's transaction.

SQLite, integration test schemas and databases before migration 008 use
the original ORM table. Once installed, the primary owns both selectors.
No fallback after a failed write or a paused gate.
"""

from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from ..db.contracts import ContractOutbox, utcnow


class DocumentWritesPaused(RuntimeError):
    """The operator temporarily fenced new document events."""


def installed(session):
    return session.get_bind().dialect.name == "postgresql" and session.scalar(
        text(
            "SELECT to_regclass('contract_outbox') = to_regclass('public.contract_outbox') "
            "AND to_regclass('public.outbox_events') IS NOT NULL"
        )
    )


def enqueue(session, task_id, *, kind="index", available_at=None):
    event_id = uuid4()
    due = available_at or utcnow()
    if installed(session):
        # The SQL function resolves the tenant from the durable task, including
        # the caller's uncommitted stage or status change.
        session.flush()
        try:
            session.execute(
                text("SELECT uploads.enqueue_document(:event_id,:task_id,:kind,:due)"),
                {"event_id": event_id, "task_id": task_id, "kind": kind, "due": due},
            )
        except DBAPIError as exc:
            if (
                getattr(exc.orig, "sqlstate", None) == "55000"
                or getattr(exc.orig, "pgcode", None) == "55000"
            ):
                raise DocumentWritesPaused from exc
            raise
    else:
        session.add(
            ContractOutbox(id=event_id, task_id=task_id, kind=kind, available_at=due)
        )
    return event_id


def pending(session, task_id):
    """Call with the task locked. Include pending future and uncertain sends."""
    if installed(session):
        return bool(
            session.scalar(
                text(
                    "SELECT EXISTS (SELECT FROM uploads.document_events "
                    "WHERE task_id=:task_id AND kind='index' AND published_at IS NULL)"
                ),
                {"task_id": task_id},
            )
        )
    return (
        session.scalar(
            select(ContractOutbox.id)
            .where(
                ContractOutbox.task_id == task_id,
                ContractOutbox.kind == "index",
                ContractOutbox.published_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def backlog(session):
    if installed(session):
        return list(
            session.execute(
                text(
                    "SELECT origin,kind,state,total,oldest_seconds FROM uploads.event_backlog"
                )
            )
        )
    now = utcnow()
    due, first = session.execute(
        select(func.count(), func.min(ContractOutbox.available_at)).where(
            ContractOutbox.published_at.is_(None),
            ContractOutbox.available_at <= now,
        )
    ).one()
    age = (now - first.replace(tzinfo=now.tzinfo)).total_seconds() if first else 0.0
    return [("contract_outbox", "document", "due", due, max(0.0, age))]
