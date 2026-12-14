"""Read-only ERP publication projected into the MES document catalog."""

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import unquote, urlsplit
from uuid import UUID

from sqlalchemy import Table, delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..db.models import (
    DocumentChunk,
    DocumentParent,
    KnowledgeBase,
    KnowledgeDocument,
    Tenant,
)
from .publication import published_predicate


class SharedLibraryUnavailable(RuntimeError):
    """The consumer could not validate or load its shared publications."""


class SharedLibraryChanged(SharedLibraryUnavailable):
    """The authority changed while the consumer was using an older view."""


@dataclass(frozen=True)
class SharedLibraryState:
    knowledge_base_ids: frozenset[UUID]
    fingerprint: str


_DOCUMENT = cast(Table, KnowledgeDocument.__table__)
_DOCUMENT_COLUMNS = tuple(column for column in _DOCUMENT.c if column.name != "created_by_user_id")


class SharedManufacturingLibrary:
    """Keep existing document and chunk IDs usable by local QA and citation APIs."""

    def __init__(
        self,
        source_session_factory: Callable[[], Session],
        knowledge_base_ids: Iterable[UUID],
        source_storage_dir: str | Path,
    ) -> None:
        self.source_session_factory = source_session_factory
        self.knowledge_base_ids = frozenset(knowledge_base_ids)
        self.source_storage_dir = Path(source_storage_dir).expanduser().resolve()

    def is_managed(self, knowledge_base_id: UUID) -> bool:
        return knowledge_base_id in self.knowledge_base_ids

    def refresh(self, local_session: Session, tenant_id: UUID) -> SharedLibraryState:
        """Refresh matching local KBs in an independent transaction before reading."""
        try:
            local_session.scalar(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update())
            shared_ids = frozenset(local_session.scalars(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.tenant_id == tenant_id,
                    KnowledgeBase.id.in_(self.knowledge_base_ids),
                    KnowledgeBase.status == "active",
                )
            ))
            if not shared_ids:
                local_session.commit()
                return SharedLibraryState(shared_ids, "")

            conditions = (_DOCUMENT.c.tenant_id == tenant_id, _DOCUMENT.c.knowledge_base_id.in_(shared_ids))
            local_docs = {
                row["id"]: dict(row)
                for row in local_session.execute(select(*_DOCUMENT_COLUMNS).where(*conditions)).mappings()
            }
            with self.source_session_factory() as source:
                if source.get_bind().dialect.name == "postgresql":
                    # Pin document metadata and its chunks to the same source commit.
                    source.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                source_docs = self._published_documents(source, tenant_id, shared_ids)
                source_doc_ids = {row["id"] for row in source_docs}
                source_file_ids = {(row["knowledge_base_id"], row["source_id"]) for row in source_docs}
                for row in local_docs.values():
                    if row["id"] not in source_doc_ids:
                        replaces_path = (row["knowledge_base_id"], row["source_id"]) in source_file_ids
                        self._retire_document(local_session, row, replaces_path=replaces_path)
                for source_doc in source_docs:
                    row = {**source_doc, "storage_uri": self._consumer_storage_uri(source_doc)}
                    previous = local_docs.get(row["id"])
                    if row == previous:
                        continue
                    if previous is None:
                        local_session.execute(_DOCUMENT.insert().values(**row))
                    else:
                        local_session.execute(_DOCUMENT.update().where(
                            *conditions, _DOCUMENT.c.id == row["id"]
                        ).values(**row))
                    for table in (DocumentParent.__table__, DocumentChunk.__table__):
                        self._replace_evidence(source, local_session, table, row)

            local_session.commit()
            return SharedLibraryState(shared_ids, self._fingerprint(source_docs))
        except SharedLibraryUnavailable:
            local_session.rollback()
            raise
        except SQLAlchemyError as exc:
            local_session.rollback()
            raise SharedLibraryUnavailable("制造共享库暂不可用。") from exc

    def require_current(self, tenant_id: UUID, state: SharedLibraryState) -> None:
        if not state.knowledge_base_ids:
            return
        try:
            with self.source_session_factory() as source:
                rows = self._published_documents(source, tenant_id, state.knowledge_base_ids)
        except SQLAlchemyError as exc:
            raise SharedLibraryUnavailable("制造共享库暂不可用。") from exc
        if self._fingerprint(rows) != state.fingerprint:
            raise SharedLibraryChanged("制造共享资料已变化，请重新查询。")

    @staticmethod
    def _published_documents(
        source: Session, tenant_id: UUID, knowledge_base_ids: frozenset[UUID],
    ) -> list[dict]:
        rows = source.execute(select(*_DOCUMENT_COLUMNS).join(
            KnowledgeBase,
            (KnowledgeBase.tenant_id == _DOCUMENT.c.tenant_id)
            & (KnowledgeBase.id == _DOCUMENT.c.knowledge_base_id),
        ).where(
            _DOCUMENT.c.tenant_id == tenant_id,
            _DOCUMENT.c.knowledge_base_id.in_(knowledge_base_ids),
            KnowledgeBase.status == "active",
            _DOCUMENT.c.status == "ready",
            published_predicate(),
        ).order_by(_DOCUMENT.c.id)).mappings()
        return [dict(row) for row in rows]

    @staticmethod
    def _replace_evidence(source: Session, local: Session, table, document: dict) -> None:
        where = SharedManufacturingLibrary._evidence_scope(table, document)
        rows = [dict(row) for row in source.execute(select(table).where(*where)).mappings()]
        local.execute(delete(table).where(*where))
        if rows:
            local.execute(table.insert(), rows)

    @staticmethod
    def _evidence_scope(table, document: dict) -> tuple:
        return (
            table.c.tenant_id == document["tenant_id"],
            table.c.knowledge_base_id == document["knowledge_base_id"],
            table.c.document_id == document["id"],
        )

    @staticmethod
    def _retire_document(session: Session, document: dict, *, replaces_path: bool) -> None:
        metadata = document["metadata_json"]
        previous = metadata.get("publication") or {}
        updates = {}
        if previous.get("state") != "withdrawn":
            updates["metadata_json"] = {
                **metadata,
                "publication": {"state": "withdrawn", "revision": previous.get("revision", 0) + 1},
            }
        if replaces_path:
            # A deleted file can be uploaded at the same path under a new document ID.
            # Its new index can reuse chunk IDs. Keep the old document ID for history.
            retired_path = f"manufacturing-shared-retired/{document['id']}"
            updates["source_id"] = hashlib.sha256(retired_path.encode()).hexdigest()
            for table in (DocumentParent.__table__, DocumentChunk.__table__):
                session.execute(delete(cast(Table, table)).where(*SharedManufacturingLibrary._evidence_scope(table, document)))
        if updates:
            session.execute(update(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id == document["tenant_id"],
                KnowledgeDocument.knowledge_base_id == document["knowledge_base_id"],
                KnowledgeDocument.id == document["id"],
            ).values(**updates))

    @staticmethod
    def _fingerprint(rows: list[dict]) -> str:
        return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()

    def _consumer_storage_uri(self, document: dict) -> str:
        source_uri = urlsplit(document["storage_uri"])
        path = PurePosixPath(unquote(source_uri.path))
        scope = (str(document["tenant_id"]), str(document["knowledge_base_id"]))
        if (source_uri.scheme != "file" or source_uri.netloc not in ("", "localhost")
                or path.parent.parts[-2:] != scope or path.name in ("", ".", "..")
                or "\\" in path.name):
            raise SharedLibraryUnavailable("制造共享库原件路径无效。")
        return self.source_storage_dir.joinpath(*scope, path.name).as_uri()
