from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from backend.app.api import document_review, knowledge_bases, qa
from backend.app.db.base import Base
from backend.app.db.models import DocumentListRevision, KnowledgeBase, KnowledgeBaseUserGrant, Tenant, User
from backend.app.db.session import create_session_factory
from backend.app.documents.shared_manufacturing_library import SharedManufacturingLibrary
from backend.app.knowledge.answer.models import AnswerResult, Citation
from backend.app.knowledge.retrieval.chunk_repository import ChunkRepository
from backend.app.security.principal import Principal
from test_document_upload_api import _set_principal, _upload_url, api_context
from datetime import datetime, timezone
from test_document_publication import indexed
from backend.app.db.models import DocumentChunk, KnowledgeDocument
from backend.app.documents.review_metadata import ManufacturingMetadata, ManufacturingReview, SourceAnchor, digest
from test_qa_api import FakeTenantConcurrencyLimiter, FakeTenantRateLimiter


def test_erp_release_is_searchable_and_withdrawable_on_mes(api_context, tmp_path):
    mes = api_context
    engine = create_engine(f"sqlite:///{(tmp_path / 'erp.sqlite').as_posix()}")
    Base.metadata.create_all(engine)
    publisher = create_session_factory(engine)
    storage = tmp_path / "erp-originals"
    erp = replace(mes, app=FastAPI(), session_factory=publisher, storage_dir=storage)
    erp.app.state.database_session_factory = publisher
    erp.app.state.settings = SimpleNamespace(document_storage_dir=storage, max_upload_bytes=1024)
    erp.app.include_router(knowledge_bases.router)
    with publisher.begin() as session:
        session.add(Tenant(id=erp.tenant_id, name="制造企业"))
        session.flush()
        session.add_all([
            KnowledgeBase(id=erp.knowledge_base_id, tenant_id=erp.tenant_id, name="制造共享"),
            User(id=erp.editor.user_id, tenant_id=erp.tenant_id, name="发布人", external_subject="editor"),
        ])
        session.flush()
        session.add(KnowledgeBaseUserGrant(
            tenant_id=erp.tenant_id, knowledge_base_id=erp.knowledge_base_id, user_id=erp.editor.user_id,
            permission="editor",
        ))

    try:
        erp.app.state.settings.manufacturing_publisher_kb_ids = frozenset({erp.knowledge_base_id})
        doc_id = indexed(erp)
        document_list = _upload_url(erp)
        path = f"{document_list}/{doc_id}"
        mes.app.include_router(document_review.router)
        mes.app.include_router(qa.router)
        mes.app.state.shared_manufacturing_library = SharedManufacturingLibrary(publisher, [mes.knowledge_base_id], storage)
        mes.app.state.settings.manufacturing_publisher_kb_ids = frozenset({mes.knowledge_base_id})
        with mes.session_factory.begin() as session:
            grant = session.scalar(select(KnowledgeBaseUserGrant).where(
                KnowledgeBaseUserGrant.user_id == mes.editor.user_id,
                KnowledgeBaseUserGrant.knowledge_base_id == mes.knowledge_base_id,
            ))
            grant.permission = "admin"
            session.add(DocumentListRevision(
                tenant_id=mes.tenant_id, knowledge_base_id=mes.knowledge_base_id, revision=uuid4(),
            ))
        cache = Mock()
        mes.app.state.document_list_cache = cache
        mes.app.state.tenant_rate_limiter = FakeTenantRateLimiter()
        mes.app.state.tenant_concurrency_limiter = FakeTenantConcurrencyLimiter()
        mes.app.state.settings.qa_rate_limit_requests = 60
        mes.app.state.settings.qa_rate_limit_window_seconds = 60
        mes.app.state.settings.qa_max_concurrent_requests_per_tenant = 2
        mes.app.state.settings.qa_concurrency_lease_seconds = 60

        def answer(question, *, scope, session):
            chunks = ChunkRepository(session).list_chunks(scope=scope)
            if not chunks:
                return AnswerResult(answer="没有可用资料", answerable=False, citations=[])
            row = chunks[0]
            return AnswerResult(answer=row.content, answerable=True, citations=[Citation(
                citation_id="资料1", document_id=row.document_id, knowledge_base_id=row.knowledge_base_id,
                document_name="policy.txt", section_path="要求", chunk_id=row.chunk_id, document_version=1,
            )])

        mes.app.state.answer_service = SimpleNamespace(answer=answer)
        _set_principal(mes, mes.editor)
        with TestClient(erp.app) as erp_client, TestClient(mes.app) as mes_client:
            question = dict(question="校准前要做什么？", knowledge_base_id=str(mes.knowledge_base_id))
            release = dict(expected_version=1, expected_revision=1, state="published", review_note="已确认原文")
            erp_library = erp_client.get("/api/knowledge-bases").json()["items"][0]
            assert erp_library["manufacturing_review_enabled"] is True
            assert erp_library["documents_read_only"] is False
            mes_library = mes_client.get("/api/knowledge-bases").json()["items"][0]
            assert mes_library["manufacturing_review_enabled"] is False
            assert mes_library["documents_read_only"] is True
            assert mes_library["permission"] == "admin"
            assert mes_client.post(document_list, files={"file": ("blocked.txt", b"example")}).status_code == 403
            assert mes_client.get(document_list).json() == {"items": []}
            assert not mes_client.post("/api/qa", json=question).json()["answerable"]
            assert erp_client.put(path + "/publication", json=release).status_code == 409
            # 已归档的制造标注不能通过 API 新增或修改。用历史快照继续验证只读投影和撤回。
            for client in (erp_client, mes_client):
                assert client.get(path + "/manufacturing-metadata").status_code == 404
                assert client.put(path + "/manufacturing-metadata", json={}).status_code == 404
            with publisher.begin() as session:
                doc = session.get(KnowledgeDocument, doc_id)
                chunk = session.get(DocumentChunk, "c"*64)
                chunk.vector_generation = "a"*32
                chunk.content_hash = digest(chunk.content)
                anchor = SourceAnchor(chunk_id=chunk.id, vector_generation=chunk.vector_generation,
                    chunk_content_hash=chunk.content_hash, quote=chunk.content, quote_sha256=digest(chunk.content))
                metadata = ManufacturingMetadata(document_family_id="calibration", document_code="CAL-01",
                    business_revision="1.0", source_kind="formal_document", document_role="instruction",
                    source_anchors=(anchor,), scope_kind="product_operation", product_models=("HC-A17",),
                    operation_codes=("OP-20",))
                review = ManufacturingReview(revision=2, state="reviewed", data=metadata,
                    data_sha256=metadata.payload_digest, document_version=doc.version,
                    document_content_hash=doc.content_hash, reviewed_by=erp.editor.user_id,
                    reviewed_at=datetime.now(timezone.utc))
                doc.metadata_json = {**doc.metadata_json, "manufacturing": review.model_dump(mode="json")}
            published = erp_client.put(path + "/publication", json=release)
            assert published.status_code == 200
            listed = mes_client.get(document_list)
            assert listed.status_code == 200, listed.text
            assert [row["id"] for row in listed.json()["items"]] == [str(doc_id)]
            result = mes_client.post("/api/qa", json=question)
            assert result.status_code == 200, result.text
            citation = result.json()["citations"][0]
            assert citation["document_id"] == str(doc_id)
            preview = f"{path}/chunks/{citation['chunk_id']}?expected_version=1"
            assert erp_client.get(preview).json()["content"] == mes_client.get(preview).json()["content"]
            assert mes_client.get(path + "/source?version=1").content == b"calibration source"
            assert mes_client.put(path + "/publication", json=release).status_code == 403

            denied = Principal(user_id=uuid4(), tenant_id=mes.tenant_id, external_subject="ungranted")
            _set_principal(mes, denied)
            assert mes_client.get(document_list).status_code == 403
            assert mes_client.get(preview).status_code == 403
            _set_principal(mes, mes.editor)

            release.update(state="withdrawn", expected_revision=published.json()["publication"]["revision"])
            def withdraw_during_answer(*args, **kwargs):
                stale_answer = answer(*args, **kwargs)
                assert erp_client.put(path + "/publication", json=release).status_code == 200
                return stale_answer

            mes.app.state.answer_service.answer = withdraw_during_answer
            assert mes_client.post("/api/qa", json=question).status_code == 409
            mes.app.state.answer_service.answer = answer
            assert not mes_client.post("/api/qa", json=question).json()["answerable"]
            assert mes_client.get(preview).status_code == 404
            assert mes_client.get(document_list).json() == {"items": []}
            assert not cache.mock_calls
    finally:
        engine.dispose()
