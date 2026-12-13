from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from langchain_core.embeddings import Embeddings
from sqlalchemy import (
    Engine,
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.db.base import Base
from backend.app.db.models import (
    EMBEDDING_DIMENSION,
    DocumentChunk,
    KnowledgeBase,
    KnowledgeDocument,
    Tenant,
    User,
)
from backend.app.documents.publication import publication
from backend.app.indexing.document_indexing_service import (
    DocumentIndexingService,
)
from backend.app.security.retrieval_scope import (
    RetrievalScope,
)
from backend.app.knowledge.keyword_tokenizer import build_keyword_text
from backend.app.knowledge.retrieval.chunk_repository import ChunkRepository


class FakeEmbeddings(Embeddings):
    def __init__(self) -> None:
        self.document_calls = 0

    def embed_documents(
        self,
        texts: list[str],
    ) -> list[list[float]]:
        self.document_calls += 1
        results: list[list[float]] = []

        for index, _text in enumerate(texts):
            vector = [0.0] * EMBEDDING_DIMENSION
            vector[index % 2] = 1.0
            results.append(vector)

        return results

    def embed_query(
        self,
        text: str,
    ) -> list[float]:
        del text
        vector = [0.0] * EMBEDDING_DIMENSION
        vector[0] = 1.0
        return vector


class WrongDimensionEmbeddings(FakeEmbeddings):
    def embed_documents(
        self,
        texts: list[str],
    ) -> list[list[float]]:
        self.document_calls += 1
        return [
            [1.0]
            for _text in texts
        ]


@dataclass(frozen=True, slots=True)
class ScopeData:
    tenant_id: UUID
    user_id: UUID
    technology_kb_id: UUID
    hr_kb_id: UUID


@pytest.fixture
def session() -> Iterator[Session]:
    engine: Engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={
            "check_same_thread": False,
        },
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(
        dbapi_connection,
        _connection_record,
    ) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    Base.metadata.create_all(engine)

    with Session(engine) as database_session:
        yield database_session

    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def scope_data(
    session: Session,
) -> ScopeData:
    tenant_id = uuid4()
    user_id = uuid4()
    technology_kb_id = uuid4()
    hr_kb_id = uuid4()

    session.add(
        Tenant(
            id=tenant_id,
            name="星海科技有限公司",
        )
    )
    session.flush()

    session.add_all([
        User(
            id=user_id,
            tenant_id=tenant_id,
            external_subject="keycloak-alice",
            name="Alice",
        ),
        KnowledgeBase(
            id=technology_kb_id,
            tenant_id=tenant_id,
            name="技术部知识库",
            visibility="restricted",
        ),
        KnowledgeBase(
            id=hr_kb_id,
            tenant_id=tenant_id,
            name="人力资源部知识库",
            visibility="restricted",
        ),
    ])
    session.commit()

    return ScopeData(
        tenant_id=tenant_id,
        user_id=user_id,
        technology_kb_id=technology_kb_id,
        hr_kb_id=hr_kb_id,
    )


def _settings() -> Settings:
    settings = object.__new__(Settings)
    settings.embedding_model = "text-embedding-v4"
    return settings


def _count(
    session: Session,
    model,
) -> int:
    return session.scalar(
        select(func.count()).select_from(model)
    ) or 0


def test_policy_persistence_legacy_read_and_scope_guards(session, scope_data, tmp_path):
    from copy import deepcopy
    from backend.app.knowledge.retrieval.chunk_repository import ChunkRepository
    path = tmp_path / "Webhook规范.txt"
    path.write_text("文档编号: RULE-B\n版本: 1.4\n生效日期: 2026年7月1日\n规则正文。", encoding="utf-8")
    service = DocumentIndexingService(session=session, settings=_settings(), embeddings=FakeEmbeddings())
    scopes = [RetrievalScope(scope_data.tenant_id, knowledge_base_id=kb) for kb in
              (scope_data.technology_kb_id, scope_data.hr_kb_id)]
    for scope in scopes:
        service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    documents = list(session.scalars(select(KnowledgeDocument)))
    own = next(doc for doc in documents if doc.knowledge_base_id == scope_data.technology_kb_id)
    assert own.metadata_json["policy"]["effective_from"] == "2026-07-01"
    for chunk in session.scalars(select(DocumentChunk)):
        assert chunk.metadata_json["policy"]["business_version"] == "1.4"
    own.metadata_json = {k: v for k, v in own.metadata_json.items() if k not in ("policy", "publication")}
    session.commit()  # Emulate a ready legacy index without document policy metadata.
    before = deepcopy(own.metadata_json)
    repository = ChunkRepository(session)
    ids = [doc.id for doc in documents]
    policies = repository.candidate_policies(scope=scopes[0], document_ids=ids)
    assert set(policies) == {str(own.id)}
    assert policies[str(own.id)]["business_version"] == "1.4"
    assert own.metadata_json == before and not session.dirty
    assert repository.candidate_policies(scope=scopes[0], document_ids=[]) == {}
    foreign = RetrievalScope(uuid4(), knowledge_base_id=scope_data.technology_kb_id)
    assert repository.candidate_policies(scope=foreign, document_ids=ids) == {}
    own.status = "failed"
    session.commit()
    assert repository.candidate_policies(scope=scopes[0], document_ids=ids) == {}


def test_reindex_refreshes_source_policy_but_preserves_governed_relations(session, scope_data, tmp_path):
    path = tmp_path / "规范.txt"
    path.write_text("文档编号: RULE-B\n版本: 1.4\n生效日期: 2026年7月1日", encoding="utf-8")
    service = DocumentIndexingService(session=session, settings=_settings(), embeddings=FakeEmbeddings())
    scope = RetrievalScope(scope_data.tenant_id, knowledge_base_id=scope_data.technology_kb_id)
    service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    doc = session.scalar(select(KnowledgeDocument))
    doc.metadata_json = {**doc.metadata_json, "policy": {**doc.metadata_json["policy"],
                         "rule_scope": "Webhook重试", "supersedes": ["RULE-A"]}}
    session.commit()
    path.write_text("文档编号: RULE-B\n版本: 1.5\n生效日期: 2026年8月1日", encoding="utf-8")
    service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    assert doc.metadata_json["policy"]["business_version"] == "1.5"
    assert doc.metadata_json["policy"]["effective_from"] == "2026-08-01"
    assert doc.metadata_json["policy"]["supersedes"] == ["RULE-A"]
    assert doc.metadata_json["policy"]["rule_scope"] == "Webhook重试"


@pytest.mark.parametrize("publisher_library", [False, True])
def test_indexes_file_and_skips_unchanged_file(
    session: Session,
    scope_data: ScopeData,
    tmp_path,
    publisher_library: bool,
) -> None:
    session.get(KnowledgeBase, scope_data.technology_kb_id).publication_mode = "auto"
    session.commit()
    file_path = tmp_path / "研发规范.txt"
    file_path.write_text(
        "星海科技研发规范测试内容。",
        encoding="utf-8",
    )

    embeddings = FakeEmbeddings()
    settings = _settings()
    if publisher_library:
        settings.manufacturing_publisher_kb_ids = frozenset({scope_data.technology_kb_id})
    service = DocumentIndexingService(
        session=session,
        settings=settings,
        embeddings=embeddings,
    )
    scope = RetrievalScope(
        tenant_id=scope_data.tenant_id,
        knowledge_base_id=(
            scope_data.technology_kb_id
        ),
    )

    first_count = service.index_file(
        file_path=file_path,
        scope=scope,
        created_by_user_id=scope_data.user_id,
    )
    second_count = service.index_file(
        file_path=file_path,
        scope=scope,
        created_by_user_id=scope_data.user_id,
    )

    assert first_count >= 1
    assert second_count == 0
    assert embeddings.document_calls == 1
    assert _count(session, KnowledgeDocument) == 1
    assert _count(session, DocumentChunk) == first_count
    for chunk in session.scalars(select(DocumentChunk)):
        assert chunk.keyword_text == build_keyword_text(chunk.content)
        assert chunk.keyword_text

    document = session.scalar(
        select(KnowledgeDocument)
    )

    assert document is not None
    assert document.status == "ready"
    if publisher_library:
        assert document.metadata_json["manufacturing_review_required"] is True
        assert publication(document)["state"] == "draft"
        assert ChunkRepository(session).list_chunks(scope=scope) == []
    else:
        assert publication(document)["state"] == "published"
        assert publication(document)["method"] == "automatic"
        assert len(ChunkRepository(session).list_chunks(scope=scope)) == first_count
    assert document.metadata_json["quality"]["review_required"] is False
    assert document.metadata_json["quality"]["cleaning"]["trace_count"] > 0
    assert all(chunk.metadata_json["cleaning_version"] == "conservative-v2"
               and chunk.metadata_json["cleaning"]["version"] == "conservative-v2"
               and chunk.metadata_json["cleaning"]["traces"]
               and chunk.metadata_json["evidence_role"] in {"content", "front_matter"}
               for chunk in session.scalars(select(DocumentChunk)))
    assert document.file_size_bytes == file_path.stat().st_size
    assert (
        document.metadata_json["chunk_count"]
        == first_count
    )


def test_ocr_quality_is_persisted_without_guessing_correct_name(session, scope_data, tmp_path, monkeypatch):
    from langchain_core.documents import Document
    from backend.app.documents.chunk_quality import annotate_chunks
    session.get(KnowledgeBase, scope_data.technology_kb_id).publication_mode = "auto"
    session.commit()
    path = tmp_path / "扫描件.pdf"
    path.write_bytes(b"fake PDF; parsing is isolated by the test")
    parsed = annotate_chunks([Document(page_content="验证负责人：周末", metadata={
        "source": str(path), "parser": "ocr", "page_start": 1, "page_end": 1,
        "chunk_type": "paragraph", "parent_key": "page:1", "chunk_in_parent": 0,
    })])
    monkeypatch.setattr("backend.app.indexing.document_indexing_service.split_file", lambda *_args, **_kwargs: parsed)
    scope = RetrievalScope(scope_data.tenant_id, knowledge_base_id=scope_data.technology_kb_id)
    service = DocumentIndexingService(session=session, settings=_settings(), embeddings=FakeEmbeddings())
    service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    document = session.scalar(select(KnowledgeDocument))
    chunk = session.scalar(select(DocumentChunk))
    assert document.status == "ready"  # Review is a warning, not a new indexing status.
    assert document.metadata_json["quality"]["review_required"] is True
    assert document.metadata_json["quality"]["ocr_chunks"] == 1
    assert chunk.metadata_json["quality"]["review_reasons"] == ["ocr_unverified"]
    assert "周末" in chunk.content
    assert publication(document)["state"] == "draft"
    assert ChunkRepository(session).list_chunks(scope=scope) == []


def test_old_chunking_version_is_rebuilt_only_on_explicit_indexing(session, scope_data, tmp_path):
    from backend.app.knowledge.rag import CHUNKING_VERSION
    path = tmp_path / "规则.txt"
    path.write_text("401不得自动重试。", encoding="utf-8")
    scope = RetrievalScope(scope_data.tenant_id, knowledge_base_id=scope_data.technology_kb_id)
    embeddings = FakeEmbeddings()
    service = DocumentIndexingService(session=session, settings=_settings(), embeddings=embeddings)
    service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id)
    document = session.scalar(select(KnowledgeDocument))
    document.metadata_json = {**document.metadata_json, "chunking_version": "structured-v3"}
    session.commit()
    session.expunge_all()
    assert service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id) > 0
    assert embeddings.document_calls == 2
    document = session.scalar(select(KnowledgeDocument))
    assert document.metadata_json["chunking_version"] == CHUNKING_VERSION == "structured-v7"
    assert service.index_file(file_path=path, scope=scope, created_by_user_id=scope_data.user_id) == 0
    assert embeddings.document_calls == 2


def test_same_file_in_two_knowledge_bases_has_distinct_chunks(
    session: Session,
    scope_data: ScopeData,
    tmp_path,
) -> None:
    file_path = tmp_path / "公共资料.txt"
    file_path.write_text(
        "同一份资料进入两个不同知识库。",
        encoding="utf-8",
    )

    service = DocumentIndexingService(
        session=session,
        settings=_settings(),
        embeddings=FakeEmbeddings(),
    )

    technology_scope = RetrievalScope(
        tenant_id=scope_data.tenant_id,
        knowledge_base_id=(
            scope_data.technology_kb_id
        ),
    )
    hr_scope = RetrievalScope(
        tenant_id=scope_data.tenant_id,
        knowledge_base_id=scope_data.hr_kb_id,
    )

    service.index_file(
        file_path=file_path,
        scope=technology_scope,
        created_by_user_id=scope_data.user_id,
    )
    service.index_file(
        file_path=file_path,
        scope=hr_scope,
        created_by_user_id=scope_data.user_id,
    )

    technology_chunk_ids = set(
        session.scalars(
            select(DocumentChunk.id).where(
                DocumentChunk.knowledge_base_id
                == scope_data.technology_kb_id
            )
        ).all()
    )
    hr_chunk_ids = set(
        session.scalars(
            select(DocumentChunk.id).where(
                DocumentChunk.knowledge_base_id
                == scope_data.hr_kb_id
            )
        ).all()
    )

    assert technology_chunk_ids
    assert hr_chunk_ids
    assert technology_chunk_ids.isdisjoint(
        hr_chunk_ids
    )


def test_embedding_failure_preserves_previous_version(
    session: Session,
    scope_data: ScopeData,
    tmp_path,
) -> None:
    session.get(KnowledgeBase, scope_data.technology_kb_id).publication_mode = "auto"
    session.commit()
    file_path = tmp_path / "稳定文档.txt"
    file_path.write_text(
        "这是已经成功入库的旧版本。",
        encoding="utf-8",
    )

    scope = RetrievalScope(
        tenant_id=scope_data.tenant_id,
        knowledge_base_id=(
            scope_data.technology_kb_id
        ),
    )

    good_service = DocumentIndexingService(
        session=session,
        settings=_settings(),
        embeddings=FakeEmbeddings(),
    )
    good_service.index_file(
        file_path=file_path,
        scope=scope,
        created_by_user_id=scope_data.user_id,
    )

    original_document = session.scalar(
        select(KnowledgeDocument)
    )
    assert original_document is not None

    original_hash = original_document.content_hash
    original_publication = dict(publication(original_document))
    assert original_publication["state"] == "published"
    original_chunk_ids = set(
        session.scalars(
            select(DocumentChunk.id)
        ).all()
    )

    file_path.write_text(
        "这是准备更新的新版本。",
        encoding="utf-8",
    )

    failing_service = DocumentIndexingService(
        session=session,
        settings=_settings(),
        embeddings=WrongDimensionEmbeddings(),
    )

    with pytest.raises(
        ValueError,
        match="文档向量维度",
    ):
        failing_service.index_file(
            file_path=file_path,
            scope=scope,
            created_by_user_id=scope_data.user_id,
        )

    session.expire_all()

    preserved_document = session.scalar(
        select(KnowledgeDocument)
    )
    preserved_chunk_ids = set(
        session.scalars(
            select(DocumentChunk.id)
        ).all()
    )

    assert preserved_document is not None
    assert preserved_document.content_hash == original_hash
    assert preserved_document.status == "ready"
    assert preserved_chunk_ids == original_chunk_ids
    assert publication(preserved_document) == original_publication
