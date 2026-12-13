from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.documents import Document
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.contracts.models import Contract, ContractBase, ContractChunk, ContractVersion, utcnow
from backend.app.contracts.search import _vector_candidates, find_evidence
from backend.app.contracts.vector_backfill import BackfillResult, backfill_vectors
from backend.app.contracts.vectors import ContractVectors
from backend.app.db.models import KnowledgeBase, Tenant
from backend.app.db.session import create_session_factory
from backend.app.knowledge.retrieval.milvus_store import VectorStoreUnavailable, vector_record_id


def _make_versions(session, states=("ready", "ready")):
    tenant = Tenant(id=uuid4(), name="演示租户")
    library = KnowledgeBase(id=uuid4(), tenant_id=tenant.id, name="合同档案")
    contract = Contract(
        id=uuid4(), tenant_id=tenant.id, knowledge_base_id=library.id,
        number="HT-001", title="采购合同", kind="采购合同",
    )
    session.add_all([tenant, library, contract])
    session.flush()
    versions = []
    created = utcnow()
    for number, state in enumerate(states, 1):
        version = ContractVersion(
            id=uuid4(), contract_id=contract.id, tenant_id=tenant.id, knowledge_base_id=library.id,
            number=number, filename=f"contract-v{number}.pdf", object_key=f"contract-v{number}.pdf",
            sha256=str(number) * 64, size_bytes=10, state=state, created_at=created + timedelta(seconds=number),
        )
        session.add(version)
        versions.append(version)
    session.flush()
    return versions


def _chunk(version, ordinal, text, *, tenant_id=None):
    return ContractChunk(
        id=f"{version.number * 100 + ordinal:064x}", version_id=version.id,
        tenant_id=tenant_id or version.tenant_id, knowledge_base_id=version.knowledge_base_id,
        ordinal=ordinal, page=ordinal, text=text,
    )


def test_payment_evidence_is_version_scoped_and_requires_an_actual_clause():
    engine = create_engine("sqlite://")
    try:
        ContractBase.metadata.create_all(engine)
        with Session(engine) as session:
            older, current = _make_versions(session)
            positive = _chunk(older, 2, "甲方收到合规发票后30日内支付全部价款。")
            session.add_all([
                _chunk(older, 1, "本附件未约定付款期限。工程竣工预计需要30日。"),
                positive,
                _chunk(older, 3, "未经核验的字段，甲方须在发票送达后5日内付款。", tenant_id=uuid4()),
                _chunk(current, 1, "甲方收到发票后90日内付款。"),
            ])
            session.flush()

            assert find_evidence(session, older, "付款期限是多久？") == [
                {"chunk_id": positive.id, "page": 2, "text": positive.text},
            ]
            older.state = "pending"
            assert find_evidence(session, older, "付款期限是多久？") == []
    finally:
        engine.dispose()


def test_vector_hits_require_authoritative_chunk_and_exact_scope():
    version = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), knowledge_base_id=uuid4())
    first = Document(id="quote-1", page_content="公开的授权原文")
    second = Document(id="quote-2", page_content="同版本的另一段原文")
    generation = uuid4().hex
    match = {"tenant_id": str(version.tenant_id), "knowledge_base_id": str(version.knowledge_base_id),
             "document_id": str(version.id), "generation": generation, "distance": 0.9}

    class VectorHits:
        def search(self, **arguments):
            assert arguments["scope"].tenant_id == version.tenant_id
            assert arguments["scope"].knowledge_base_ids == {version.knowledge_base_id}
            assert arguments["generations"] == [generation]
            return [
                {**match, "chunk_id": first.id, "document_id": str(uuid4())},
                {**match, "chunk_id": second.id, "tenant_id": str(uuid4())},
                {**match, "chunk_id": "not-in-sql"},
                {**match, "chunk_id": second.id, "generation": version.id.hex},
                {**match, "chunk_id": second.id, "text": "向量侧提供的非权威正文"},
                {**match, "chunk_id": second.id},
            ]

    assert _vector_candidates(VectorHits(), [1.0], version, {first.id: first, second.id: second}, generation) == [second]


def _vectors(embed, upsert, *, model="fixture", collection="contracts_fixture", count=None):
    return ContractVectors(
        SimpleNamespace(embed_documents=embed),
        SimpleNamespace(uri="http://milvus", collection=collection, upsert=upsert, count=count),
        embedding_base_url="http://fixture/v1", embedding_model=model,
    )


def test_index_writes_stable_version_generation_and_checks_scope_before_embedding():
    version = SimpleNamespace(id=uuid4(), number=1, tenant_id=uuid4(), knowledge_base_id=uuid4())
    chunk = _chunk(version, 1, "甲方收到发票后90日内付款。")
    embedded = []
    upserts = []

    def embed(texts):
        embedded.append(texts)
        return [[1.0] * 1024 for _ in texts]

    vectors = _vectors(embed, upserts.append)
    generation = vectors.generation(version)
    assert vectors.index(version, [chunk]) == vectors.fingerprint
    vectors.index(version, [chunk])
    assert generation != version.id.hex
    assert _vectors(embed, upserts.append).generation(version) == generation
    assert _vectors(embed, upserts.append, model="next").generation(version) != generation
    assert _vectors(embed, upserts.append, collection="contracts_next").generation(version) != generation
    assert [batch[0]["id"] for batch in upserts] == [vector_record_id(chunk.id, generation)] * 2
    assert upserts[0][0]["generation"] == generation
    assert upserts[0][0]["document_id"] == str(version.id)

    with pytest.raises(ValueError, match="归属不一致"):
        vectors.index(version, [_chunk(version, 2, "其他租户正文", tenant_id=uuid4())])
    assert embedded == [[chunk.text], [chunk.text]]


def test_backfill_resumes_after_partial_progress_and_does_not_publish_versions():
    engine = create_engine("sqlite://")
    try:
        ContractBase.metadata.create_all(engine)
        factory = create_session_factory(engine)
        with factory.begin() as session:
            older, current, pending = _make_versions(session, ("ready", "ready", "pending"))
            contract = session.get(Contract, current.contract_id)
            contract.current_version_id = current.id
            contract.current_version_no = current.number
            contract.latest_version_no = pending.number
            session.add_all([_chunk(version, 1, "甲方验收后30日内付款。") for version in (older, current, pending)])

        writes = []
        ready_to_finish = False

        def upsert(records):
            version_id = records[0]["document_id"]
            writes.append(version_id)
            if version_id == str(current.id) and not ready_to_finish:
                raise VectorStoreUnavailable("no strong confirmation")

        vectors = _vectors(lambda texts: [[1.0] * 1024 for _ in texts], upsert)
        assert backfill_vectors(factory, vectors, limit=1) == BackfillResult(selected=1)
        assert writes == []
        with pytest.raises(VectorStoreUnavailable):
            backfill_vectors(factory, vectors, apply=True)
        with factory() as session:
            assert vectors.is_ready(session.get(ContractVersion, older.id))
            assert not vectors.is_ready(session.get(ContractVersion, current.id))
        ready_to_finish = True
        assert backfill_vectors(factory, vectors, apply=True, version_ids=[pending.id]) == BackfillResult(selected=0)
        assert backfill_vectors(factory, vectors, apply=True) == BackfillResult(selected=1, indexed=1)
        assert backfill_vectors(factory, vectors, apply=True) == BackfillResult(selected=0)
        assert writes == [str(older.id), str(current.id), str(current.id)]
        with factory() as session:
            assert vectors.is_ready(session.get(ContractVersion, current.id))
            assert session.get(Contract, contract.id).current_version_id == current.id
            assert session.get(ContractVersion, pending.id).state == "pending"
            assert session.get(ContractVersion, pending.id).vector_index_fingerprint is None
            assert not _vectors(None, None, model="next").is_ready(session.get(ContractVersion, current.id))
    finally:
        engine.dispose()


def test_search_observes_only_authoritative_vector_hits_and_falls_back_when_service_fails():
    engine = create_engine("sqlite://")
    try:
        ContractBase.metadata.create_all(engine)
        with Session(engine) as session:
            version, _ = _make_versions(session)
            chunk = _chunk(version, 1, "甲方验收后30日内付款。")
            session.add(chunk)
            generation = uuid4().hex
            match = {"tenant_id": str(version.tenant_id), "knowledge_base_id": str(version.knowledge_base_id),
                     "document_id": str(version.id), "generation": generation, "distance": 0.9, "chunk_id": chunk.id}
            hits = []

            def search(**_):
                return [{**match, "generation": version.id.hex}, match]

            def fail(**_):
                raise VectorStoreUnavailable("fixture outage")

            for vector_store in (SimpleNamespace(search=search), SimpleNamespace(search=fail)):
                evidence = find_evidence(session, version, "付款期限是多久？", query_vector=[1.0],
                                         vector_store=vector_store, vector_generation=generation,
                                         vector_observer=hits.append)
                assert evidence[0]["chunk_id"] == chunk.id
            assert hits == [1, 0]
    finally:
        engine.dispose()


def test_backfill_repairs_a_restored_stamp_when_its_generation_is_missing(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'contracts.sqlite').as_posix()}")
    try:
        ContractBase.metadata.create_all(engine)
        factory = create_session_factory(engine)
        with factory.begin() as session:
            version, _ = _make_versions(session)
            session.add(_chunk(version, 1, "甲方验收后30日内付款。"))

        visible = 0
        writes = 0
        reject_rebuild = False

        def upsert(records):
            nonlocal visible, writes
            writes += 1
            if reject_rebuild:
                with factory() as session:
                    assert not vectors.is_ready(session.get(ContractVersion, version.id))
                raise VectorStoreUnavailable("rebuild unavailable")
            visible = len(records)

        def count(expression):
            assert f'tenant_id == "{version.tenant_id}"' in expression
            assert f'knowledge_base_id == "{version.knowledge_base_id}"' in expression
            assert f'document_id == "{version.id}"' in expression
            assert f'generation == "{vectors.generation(version)}"' in expression
            return visible

        vectors = _vectors(lambda texts: [[1.0] * 1024 for _ in texts], upsert, count=count)
        options = {"version_ids": [version.id]}
        assert backfill_vectors(factory, vectors, apply=True, **options) == BackfillResult(selected=1, indexed=1)
        assert backfill_vectors(factory, vectors, apply=True, verify_existing=True, **options) == BackfillResult(selected=0)
        visible = 0
        assert backfill_vectors(factory, vectors, **options) == BackfillResult(selected=0)
        assert backfill_vectors(factory, vectors, verify_existing=True, **options) == BackfillResult(selected=1)
        with factory() as session:
            assert vectors.is_ready(session.get(ContractVersion, version.id))
        reject_rebuild = True
        with pytest.raises(VectorStoreUnavailable):
            backfill_vectors(factory, vectors, apply=True, verify_existing=True, **options)
        with factory() as session:
            assert not vectors.is_ready(session.get(ContractVersion, version.id))
        reject_rebuild = False
        assert backfill_vectors(factory, vectors, apply=True, **options) == BackfillResult(selected=1, indexed=1)
        assert backfill_vectors(factory, vectors, apply=True, verify_existing=True, **options) == BackfillResult(selected=0)
        assert writes == 3
    finally:
        engine.dispose()
