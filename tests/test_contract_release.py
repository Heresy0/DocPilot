import json
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from uuid import UUID

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pypdf import PdfReader
from pypdf.generic import IndirectObject
from sqlalchemy import MetaData, create_engine, event, inspect, select

from backend.app.contracts.__main__ import upgrade
from backend.app.contracts.config import ContractSettings
from backend.app.contracts.evidence import GroundedPaymentSummary, RankedPaymentSummary, field_clues, payment_excerpt
from backend.app.retrieval.reranker import RerankError, RerankResult
from backend.app.contracts.main import create_app
from backend.app.contracts.models import utcnow
from backend.app.contracts.search import _has_payment_clause
from backend.app.contracts.worker import DocumentWorker, parse_contract_pdf
from backend.app.db.bootstrap import bootstrap_initial_tenant
from backend.app.db.session import create_session_factory
from scripts.contract_demo import generate


def test_demo_pdfs_have_renderable_indirect_page_streams(tmp_path):
    generate(tmp_path)
    files = list(tmp_path.glob("*.pdf"))
    assert files
    for path in files:
        reader = PdfReader(path, strict=True)
        for page in reader.pages:
            assert isinstance(page.raw_get("/Contents"), IndirectObject)
            assert page.extract_text().strip()


def test_migration_is_independent_and_repeatable():
    engine = create_engine("sqlite://")
    try:
        upgrade(engine)
        upgrade(engine)
        schema = inspect(engine)
        assert "contract_schema_version" in schema.get_table_names()
        assert "document_indexing_jobs" not in schema.get_table_names()
        assert any(item["referred_table"] == "contract_versions" for item in schema.get_foreign_keys("contracts"))
    finally:
        engine.dispose()


def test_postgres_migration_defers_current_version_foreign_key():
    output = StringIO()
    config = Config(output_buffer=output)
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "backend/app/contracts/migrations"))
    command.upgrade(config, "head", sql=True)
    statements = output.getvalue()
    assert statements.index("CREATE TABLE contract_versions") < statements.index("ADD CONSTRAINT fk_contract_current_version")
    assert statements.count("fk_contract_current_version") == 1


def test_vector_readiness_migration_preserves_existing_published_versions():
    engine = create_engine("sqlite://")
    try:
        config = Config()
        config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "backend/app/contracts/migrations"))
        tenant_id, library_id, contract_id, version_id = [uuid4().hex for _ in range(4)]
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "contract0001")
            metadata = MetaData()
            metadata.reflect(bind=connection, only=["tenants", "knowledge_bases", "contracts", "contract_versions"])
            tenants, libraries = (metadata.tables[name] for name in ("tenants", "knowledge_bases"))
            contracts, versions = (metadata.tables[name] for name in ("contracts", "contract_versions"))
            connection.execute(tenants.insert().values(id=tenant_id, name="Tenant", status="active"))
            connection.execute(libraries.insert().values(id=library_id, tenant_id=tenant_id, name="Library",
                                                         visibility="restricted", status="active"))
            connection.execute(contracts.insert().values(id=contract_id, tenant_id=tenant_id, knowledge_base_id=library_id,
                                                         number="HT-001", title="Published", kind="purchase", created_at=utcnow(),
                                                         current_version_no=0, latest_version_no=1))
            connection.execute(versions.insert().values(id=version_id, contract_id=contract_id, tenant_id=tenant_id,
                                                        knowledge_base_id=library_id, number=1, state="ready", filename="sample.pdf",
                                                        object_key="fixture.pdf", sha256="0" * 64, size_bytes=10, created_at=utcnow(),
                                                        field_evidence={"fixture": True}))
            connection.execute(contracts.update().where(contracts.c.id == contract_id).values(
                current_version_id=version_id, current_version_no=1,
            ))
        upgrade(engine)
        with engine.connect() as connection:
            metadata.reflect(bind=connection, only=["contract_versions"], extend_existing=True)
            version = connection.execute(select(metadata.tables["contract_versions"])).one()
            assert (version.id, version.state, version.field_evidence) == (version_id, "ready", {"fixture": True})
            assert version.vector_index_fingerprint is None and version.vector_indexed_at is None
            assert connection.execute(select(contracts.c.current_version_id)).scalar_one() == version_id
    finally:
        engine.dispose()


def test_chinese_demo_corpus_has_exact_quote_and_page(tmp_path):
    generate(tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 6
    for row in manifest:
        documents = parse_contract_pdf(tmp_path / row["filename"])
        chunks = [SimpleNamespace(id=str(index), text=doc.page_content, page=doc.metadata["page"])
                  for index, doc in enumerate(documents)]
        clues = field_clues(chunks)
        assert any(row["fields"]["party_a"] in clue["text"] and clue["page"] == 1 for clue in clues["party_a"])
        qualifying = [chunk for chunk in chunks if _has_payment_clause(chunk.text)]
        expected = row["expected_evidence"]
        if expected is None:
            assert qualifying == []
        else:
            assert any(chunk.page == expected["page"] and expected["text"] in chunk.text for chunk in qualifying)


def test_empty_migrated_database_can_run_the_synthetic_demo(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'contracts.sqlite').as_posix()}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        upgrade(engine)
        sessions = create_session_factory(engine)
        with sessions() as session:
            bootstrap_initial_tenant(session, tenant_name="合成合同企业", department_name="合同管理",
                                     external_subject="offline-fixture", user_name="评测员工")
        source = tmp_path / "fixtures"
        generate(source)
        settings = ContractSettings("sqlite://", tmp_path / "originals", "https://issuer.example.test",
                                    "https://issuer.example.test/jwks", "contracts", "contracts")
        verifier = SimpleNamespace(verify=lambda _: SimpleNamespace(subject="offline-fixture"))
        worker = DocumentWorker(sessions, settings.storage_root)
        with TestClient(create_app(settings, session_factory=sessions, token_verifier=verifier),
                        headers={"Authorization": "Bearer local-test"}) as client:
            library = next(row["id"] for row in client.get("/api/contract-libraries").json()
                           if row["permission"] == "admin")
            contracts, versions = {}, {}
            for case in json.loads((source / "manifest.json").read_text(encoding="utf-8")):
                number, filename = case["number"], case["filename"]
                if number not in contracts:
                    created = client.post("/api/contracts", json={"library_id": library, "number": number,
                                          "title": case["title"], "kind": case["kind"]})
                    assert created.status_code == 201, created.text
                    contracts[number] = created.json()["id"]
                original = (source / filename).read_bytes()
                uploaded = client.post(f"/api/contracts/{contracts[number]}/versions",
                                       files={"file": (filename, original, "application/pdf")},
                                       data={"fields": json.dumps(case["fields"])})
                assert uploaded.status_code == 202, uploaded.text
                version = uploaded.json()
                versions[number, version["number"]] = version["id"]
                assert worker.run(UUID(version["task"]["id"])) == "succeeded"
            compared = client.post("/api/contracts/compare", json={
                "question": "找出与明川科技有限公司签订的合同，比较付款期限。",
            }).json()
            assert compared["count"] == 3 and not compared["truncated"]
            rows = {row["contract_id"]: row for row in compared["rows"]}
            assert rows[contracts["HT-003"]]["status"] == "insufficient_evidence"
            for number, days in (("HT-001", 45), ("HT-002", 15)):
                assert any(quote["page"] == 2 and f"{days}日" in quote["text"]
                           for quote in rows[contracts[number]]["evidence"])
            contract_id, version_id = contracts["HT-001"], versions["HT-001", 1]
            historical = client.post("/api/contracts/compare", json={"question": "比较付款期限",
                                     "contract_ids": [contract_id], "version_id": version_id}).json()
            assert any(quote["page"] == 2 and "30日" in quote["text"] for quote in historical["rows"][0]["evidence"])
            downloaded = client.get(f"/api/contracts/{contract_id}/versions/{version_id}/file")
            assert downloaded.content == (source / "HT-001-V1.pdf").read_bytes()
    finally:
        engine.dispose()


def test_model_excerpt_is_verified_against_complete_local_evidence():
    contract = uuid4()
    quote = "甲方应在收到发票后30日内完成付款。"
    evidence = [{"chunk_id": "only_authorized", "text": "双方未约定付款方式。\n" + quote, "page": 4}]

    def response(**kwargs):
        body = json.loads(kwargs["messages"][1]["content"])
        assert len(body["evidence"]) == 1
        excerpts = [
            {"chunk_id": "unknown", "text": quote},
            {"chunk_id": "only_authorized", "text": "甲方应在收到发票后15日内完成付款。"},
            {"chunk_id": "only_authorized", "text": "收到发票后30日内完成付款"},
            {"chunk_id": "only_authorized", "text": quote},
        ]
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({"excerpts": excerpts}, ensure_ascii=False),
        ))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=response)))
    model = GroundedPaymentSummary(client, "test-model")
    selected = model.select("付款期限", [{"contract_id": contract, "evidence": evidence}])
    assert selected == {contract: {"chunk_id": "only_authorized", "text": quote}}
    assert payment_excerpt(evidence) == selected[contract]


def test_ranked_summary_scores_only_exact_payment_sentences_and_tolerates_unavailability():
    first, missing, degraded = uuid4(), uuid4(), uuid4()
    early = "合同生效后7日内支付预付款。"
    final = "甲方应在收到发票后30日内完成付款。"
    other = "经甲方确认验收后15日内付清项目款项。"
    rows = [
        {"contract_id": first, "evidence": [{"chunk_id": "a", "text": early}, {"chunk_id": "b", "text": final}]},
        {"contract_id": missing, "evidence": [{"chunk_id": "c", "text": "双方未约定付款方式。"}]},
        {"contract_id": degraded, "evidence": [{"chunk_id": "d", "text": other}]},
    ]

    def rerank(*, query, documents, top_n):
        assert query == "发票后的付款期限" and top_n == 1
        if documents == [other]:
            raise RerankError("model unavailable")
        assert documents == [early, final]
        return [RerankResult(index=1, relevance_score=0.7)]

    summary = RankedPaymentSummary(SimpleNamespace(rerank=rerank))
    assert summary.select("发票后的付款期限", rows) == {first: {"chunk_id": "b", "text": final}}
