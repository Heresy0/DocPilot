from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.app.db.models import DocumentChunk, KnowledgeDocument, VectorSyncJob
from backend.app.indexing.vector_sync_service import VectorSyncService, enqueue_vector_delete
from backend.app.indexing.document_indexing_service import DocumentIndexingService
from backend.app.security.retrieval_scope import RetrievalScope
from test_document_indexing_service import session, scope_data, FakeEmbeddings, _settings


def indexed(session, scope_data, tmp_path):
    scope = RetrievalScope(scope_data.tenant_id, scope_data.technology_kb_id)
    path = tmp_path / "vector-lifecycle.txt"
    path.write_text("旧版本规范内容。", encoding="utf-8")
    service = DocumentIndexingService(session=session, settings=_settings(), embeddings=FakeEmbeddings())
    service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    doc = session.scalar(select(KnowledgeDocument))
    return scope, path, service, doc.id, doc.content_hash


def test_vector_failure_does_not_replace_published_document(session, scope_data, tmp_path, indexing_vector_store):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    old_ids = set(session.scalars(select(DocumentChunk.id)))
    indexing_vector_store.fail = True
    path.write_text("新版本规范内容。", encoding="utf-8")
    with pytest.raises(RuntimeError):
        service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    doc = session.get(KnowledgeDocument, doc_id)
    assert doc.status == "ready" and doc.content_hash == old_hash and doc.version == 1
    assert set(session.scalars(select(DocumentChunk.id))) == old_ids
    assert session.scalar(select(VectorSyncJob.id)) is None


def test_failed_publication_leaves_only_unpublished_orphan_and_gc_keeps_current(session, scope_data, tmp_path,
        indexing_vector_store, monkeypatch):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    current = set(indexing_vector_store.records)
    path.write_text("未能发布的新版本。", encoding="utf-8")
    def fail_commit():
        raise RuntimeError("simulated SQL publication failure")
    with monkeypatch.context() as context:
        context.setattr(session, "commit", fail_commit)
        with pytest.raises(RuntimeError):
            service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    assert session.get(KnowledgeDocument, doc_id).content_hash == old_hash
    assert set(indexing_vector_store.records) > current
    for row in indexing_vector_store.records.values():
        row["created_at"] = 1
    cleaned = VectorSyncService(session, indexing_vector_store).cleanup_orphans(limit=1)
    assert cleaned == 1
    assert set(indexing_vector_store.records) == current


def test_outbox_delete_survives_sql_document_deletion_and_retries(session, scope_data, tmp_path, indexing_vector_store):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    enqueue_vector_delete(session, scope=scope, document_id=doc_id)
    session.delete(session.get(KnowledgeDocument, doc_id))
    session.commit()
    sync = VectorSyncService(session, indexing_vector_store)
    indexing_vector_store.fail = True
    assert sync.run_once()
    job = session.scalar(select(VectorSyncJob))
    assert job.status == "queued" and job.attempt_count == 1
    assert indexing_vector_store.records
    indexing_vector_store.fail = False
    job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    session.commit()
    assert sync.run_once()
    assert job.status == "succeeded" and job.payload == {}
    assert not indexing_vector_store.records


def test_migration_import_is_idempotent_and_clears_vector_payload(session, scope_data, tmp_path, indexing_vector_store):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    records = [{k: v for k, v in row.items() if k not in ("id", "created_at")}
               for row in indexing_vector_store.records.values()]
    job = VectorSyncJob(tenant_id=scope.tenant_id, knowledge_base_id=scope.knowledge_base_id,
                       document_id=doc_id, operation="upsert", payload={"records": records})
    session.add(job)
    session.commit()
    count = len(indexing_vector_store.records)
    sync = VectorSyncService(session, indexing_vector_store)
    assert sync.run_once() and job.status == "succeeded"
    assert job.payload == {} and len(indexing_vector_store.records) == count
    assert not sync.run_once()


def test_delete_handoff_leaves_delete_queued_and_still_imports_vectors(session, scope_data, tmp_path,
        indexing_vector_store):
    scope, _, _, doc_id, _ = indexed(session, scope_data, tmp_path)
    delete_id = uuid4()
    enqueue_vector_delete(session, scope=scope, document_id=delete_id)
    delete = session.scalar(select(VectorSyncJob).where(VectorSyncJob.document_id == delete_id))
    delete.created_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    records = [{k: v for k, v in row.items() if k not in ("id", "created_at")}
               for row in indexing_vector_store.records.values()]
    upsert = VectorSyncJob(tenant_id=scope.tenant_id, knowledge_base_id=scope.knowledge_base_id,
                           document_id=doc_id, operation="upsert", payload={"records": records})
    session.add(upsert)
    session.commit()

    sync = VectorSyncService(session, indexing_vector_store)
    assert sync.run_once(delete_enabled=False)
    assert upsert.status == "succeeded"
    assert delete.status == "queued" and delete.attempt_count == 0
    assert not sync.run_once(delete_enabled=False)
    assert sync.run_once()
    assert delete.status == "succeeded" and delete.attempt_count == 1


def test_retired_import_generation_is_not_resurrected(session, scope_data, tmp_path, indexing_vector_store):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    records = list(indexing_vector_store.records.values())
    session.add(VectorSyncJob(tenant_id=scope.tenant_id, knowledge_base_id=scope.knowledge_base_id,
        document_id=doc_id, operation="upsert", payload={"records": records}))
    session.delete(session.get(KnowledgeDocument, doc_id))
    session.commit()
    indexing_vector_store.records = {}
    assert VectorSyncService(session, indexing_vector_store).run_once()
    assert not indexing_vector_store.records


def test_missing_remote_vectors_are_rebuilt_instead_of_idempotently_skipped(session, scope_data, tmp_path,
        indexing_vector_store):
    scope, path, service, doc_id, old_hash = indexed(session, scope_data, tmp_path)
    indexing_vector_store.records = {}
    assert service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id) > 0
    assert indexing_vector_store.records
    assert session.get(KnowledgeDocument, doc_id).content_hash == old_hash


def test_routed_vector_sync_does_not_claim_another_knowledge_base(session, scope_data):
    owner = RetrievalScope(scope_data.tenant_id, scope_data.technology_kb_id)
    other = RetrievalScope(scope_data.tenant_id, uuid4())
    owned_doc, other_doc = uuid4(), uuid4()
    enqueue_vector_delete(session, scope=other, document_id=other_doc)
    enqueue_vector_delete(session, scope=owner, document_id=owned_doc)
    session.commit()
    store = Mock()
    worker = VectorSyncService(session, store, scopes=frozenset({(owner.tenant_id, owner.knowledge_base_id)}))
    assert worker.run_once()
    assert not worker.run_once()
    store.delete.assert_called_once_with(scope=owner, document_id=owned_doc, generation=None)
    jobs = {job.document_id: job for job in session.scalars(select(VectorSyncJob)).all()}
    assert jobs[other_doc].status == "queued"
    assert jobs[owned_doc].status == "succeeded"


def test_routed_orphan_cleanup_rechecks_scope_from_milvus(session, scope_data):
    owner = RetrievalScope(scope_data.tenant_id, scope_data.technology_kb_id)
    other = uuid4()
    document_id, generation = uuid4(), uuid4().hex
    store = Mock()
    store.old_records.return_value = [
        dict(tenant_id=str(owner.tenant_id), knowledge_base_id=str(kb), document_id=str(document_id), generation=generation)
        for kb in (other, owner.knowledge_base_id)
    ]
    scopes = frozenset({(owner.tenant_id, owner.knowledge_base_id)})
    cleaned = VectorSyncService(session, store, scopes=scopes).cleanup_orphans()
    assert cleaned == 1
    assert store.old_records.call_args.kwargs["scopes"] == scopes
    store.delete.assert_called_once_with(scope=owner, document_id=document_id, generation=generation)
