from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
from backend.app.db.models import DocumentChunk, DocumentParent, KnowledgeBase, KnowledgeDocument, Tenant
from backend.app.documents.publication import is_published
from backend.app.documents.shared_manufacturing_library import (
    SharedLibraryChanged,
    SharedLibraryUnavailable,
    SharedManufacturingLibrary,
)
from backend.app.knowledge.retrieval.chunk_repository import ChunkRepository
from backend.app.security.retrieval_scope import RetrievalScope


@pytest.fixture
def databases():
    tenant_id, shared_id, private_id = uuid4(), uuid4(), uuid4()
    publisher, consumer = create_engine("sqlite://"), create_engine("sqlite://")
    for engine in (publisher, consumer):
        event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys = ON"))
        Base.metadata.create_all(engine)
        with sessionmaker(engine).begin() as session:
            session.add(Tenant(id=tenant_id, name="制造企业"))
            session.flush()
            session.add_all([
                KnowledgeBase(id=shared_id, tenant_id=tenant_id, name="制造共享"),
                KnowledgeBase(id=private_id, tenant_id=tenant_id, name="专用手册"),
            ])
    yield sessionmaker(publisher), sessionmaker(consumer), tenant_id, shared_id, private_id
    publisher.dispose()
    consumer.dispose()


def document(tenant_id, knowledge_base_id, state="published"):
    doc_id = uuid4()
    return KnowledgeDocument(
        id=doc_id, tenant_id=tenant_id, knowledge_base_id=knowledge_base_id,
        source_id=str(doc_id), file_name="首件检验.txt",
        storage_uri=f"file:///app/data/documents/{tenant_id}/{knowledge_base_id}/inspection.txt",
        mime_type="text/plain", status="ready", version=1,
        content_hash="a" * 64, metadata_json={"publication": {"state": state, "revision": 1}},
    )


def add_evidence(session, doc, key):
    scope = {
        "tenant_id": doc.tenant_id, "knowledge_base_id": doc.knowledge_base_id, "document_id": doc.id,
        "vector_generation": key * 32, "content_hash": "b" * 64, "content": "首件必须检查两件。",
    }
    parent_id = key * 64
    chunk_id = "c" * 63 + key
    session.add_all([
        DocumentParent(
            id=parent_id, document_version=doc.version, document_content_hash=doc.content_hash,
            first_chunk_index=0, last_chunk_index=0, **scope,
        ),
        DocumentChunk(
            id=chunk_id, parent_id=parent_id, chunk_index=0, keyword_text="首件 检查",
            chunking_version="structured-v7", embedding_model="test", **scope,
        ),
    ])
    return chunk_id


def test_shared_publication_is_projected_with_same_evidence_ids_and_can_be_withdrawn(databases, tmp_path):
    publisher, consumer, tenant_id, shared_id, private_id = databases
    published = document(tenant_id, shared_id)
    draft = document(tenant_id, shared_id, state="draft")
    excluded = document(tenant_id, private_id)
    local_only = document(tenant_id, private_id)
    doc_id, draft_id, excluded_id, local_only_id = published.id, draft.id, excluded.id, local_only.id
    with publisher.begin() as session:
        session.add_all([published, draft, excluded])
        session.flush()
        chunk_id = add_evidence(session, published, "1")
        add_evidence(session, draft, "2")
    with consumer.begin() as session:
        session.add(local_only)
    library = SharedManufacturingLibrary(publisher, [shared_id], tmp_path)
    scope = RetrievalScope(tenant_id, knowledge_base_id=shared_id)
    with consumer() as session:
        state = library.refresh(session, tenant_id)
        doc = session.get(KnowledgeDocument, doc_id)
        assert is_published(doc)
        assert doc.storage_uri == (tmp_path / str(tenant_id) / str(shared_id) / "inspection.txt").as_uri()
        assert session.get(KnowledgeDocument, draft_id) is None
        assert session.get(KnowledgeDocument, excluded_id) is None
        assert session.get(KnowledgeDocument, local_only_id) is not None
        assert [row.chunk_id for row in ChunkRepository(session).list_chunks(scope=scope)] == [chunk_id]
        assert session.get(DocumentParent, "1" * 64).document_id == doc_id
        assert library.refresh(session, tenant_id) == state
    library.require_current(tenant_id, state)

    with publisher.begin() as session:
        session.get(KnowledgeDocument, doc_id).metadata_json = {
            "publication": {"state": "withdrawn", "revision": 2},
        }
    with pytest.raises(SharedLibraryChanged):
        library.require_current(tenant_id, state)
    with consumer() as session:
        withdrawn = library.refresh(session, tenant_id)
        assert not is_published(session.get(KnowledgeDocument, doc_id))
        assert session.get(DocumentChunk, chunk_id) is not None
        assert ChunkRepository(session).list_chunks(scope=scope) == []
    library.require_current(tenant_id, withdrawn)

    with publisher.begin() as session:
        doc = session.get(KnowledgeDocument, doc_id)
        doc.version = 2
        doc.content_hash = "d" * 64
        doc.metadata_json = {"publication": {"state": "published", "revision": 3}}
        session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc_id))
        session.execute(delete(DocumentParent).where(DocumentParent.document_id == doc_id))
        replacement_chunk = add_evidence(session, doc, "3")
    with consumer() as session:
        library.refresh(session, tenant_id)
        assert session.get(KnowledgeDocument, doc_id).version == 2
        assert session.get(DocumentChunk, chunk_id) is None
        assert [row.chunk_id for row in ChunkRepository(session).list_chunks(scope=scope)] == [replacement_chunk]


def test_projection_is_atomic_when_publisher_raw_file_has_the_wrong_scope(databases, tmp_path):
    publisher, consumer, tenant_id, shared_id, _ = databases
    first, invalid = document(tenant_id, shared_id), document(tenant_id, shared_id)
    first.id = uuid4()
    invalid.storage_uri = "file:///app/data/documents/other-scope/inspection.txt"
    with publisher.begin() as session:
        session.add_all([first, invalid])
    library = SharedManufacturingLibrary(publisher, [shared_id], tmp_path)
    with consumer() as session:
        with pytest.raises(SharedLibraryUnavailable, match="原件路径无效"):
            library.refresh(session, tenant_id)
        assert session.query(KnowledgeDocument).count() == 0


def test_path_reused_after_hard_delete_preserves_old_document_id(databases, tmp_path):
    publisher, consumer, tenant_id, shared_id, _ = databases
    original = document(tenant_id, shared_id)
    original_id, source_id = original.id, original.source_id
    with publisher.begin() as session:
        session.add(original)
        session.flush()
        chunk_id = add_evidence(session, original, "1")
    library = SharedManufacturingLibrary(publisher, [shared_id], tmp_path)
    with consumer() as session:
        library.refresh(session, tenant_id)

    replacement = document(tenant_id, shared_id)
    replacement_id = replacement.id
    replacement.source_id = source_id
    with publisher.begin() as session:
        session.delete(session.get(KnowledgeDocument, original_id))
        session.flush()
        session.add(replacement)
        session.flush()
        assert add_evidence(session, replacement, "1") == chunk_id
    with consumer() as session:
        library.refresh(session, tenant_id)
        assert not is_published(session.get(KnowledgeDocument, original_id))
        assert is_published(session.get(KnowledgeDocument, replacement_id))
        assert session.get(DocumentChunk, chunk_id).document_id == replacement_id
