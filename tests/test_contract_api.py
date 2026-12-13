import json
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
from docx import Document as WordDocument
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.contracts.config import ContractSettings
from backend.app.contracts.main import create_app
from backend.app.contracts.models import ContractBase, ContractChunk, ContractExtraction, ContractFieldReview
from backend.app.contracts.search import _has_payment_clause
from backend.app.contracts.worker import DocumentWorker, RejectedDocument
from backend.app.db.models import KnowledgeBase, KnowledgeBaseUserGrant, Tenant, User
from backend.app.db.session import create_session_factory
from backend.app.knowledge.retrieval.reranker import BaseReranker, RerankResult
from backend.app.security.oidc import OidcClaims, TokenVerificationError
from scripts.contract_demo import pdf


def auth(subject="editor"):
    return {"Authorization": f"Bearer {subject}"}


class StubTokenVerifier:
    def verify(self, token):
        if token not in {"editor", "viewer", "outsider"}:
            raise TokenVerificationError("测试令牌无效")
        return OidcClaims(subject=token)


@dataclass
class ContractWorkspace:
    client: TestClient
    sessions: sessionmaker[Session]
    storage: Path
    library: UUID
    foreign_library: UUID
    tenant: UUID
    viewer: UUID


@pytest.fixture
def workspace(tmp_path):
    url = f"sqlite:///{(tmp_path / 'metadata.sqlite').as_posix()}"
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    ContractBase.metadata.create_all(engine)
    sessions = create_session_factory(engine)
    with sessions.begin() as session:
        home, foreign = Tenant(name="合同租户"), Tenant(name="其他租户")
        session.add_all([home, foreign])
        session.flush()
        library = KnowledgeBase(tenant_id=home.id, name="本租户合同库", visibility="restricted")
        foreign_library = KnowledgeBase(tenant_id=foreign.id, name="外租户合同库", visibility="restricted")
        editor = User(tenant_id=home.id, external_subject="editor", name="合同编辑者")
        viewer = User(tenant_id=home.id, external_subject="viewer", name="合同查阅者")
        outsider = User(tenant_id=foreign.id, external_subject="outsider", name="外租户用户")
        session.add_all([library, foreign_library, editor, viewer, outsider])
        session.flush()
        session.add_all([
            KnowledgeBaseUserGrant(tenant_id=user.tenant_id, knowledge_base_id=scope.id, user_id=user.id,
                                   permission=permission)
            for user, scope, permission in [(editor, library, "editor"), (viewer, library, "viewer"),
                                            (outsider, foreign_library, "editor")]
        ])
    storage = tmp_path / "managed"
    config = ContractSettings(url, storage, "https://issuer.example/realms/contracts",
                              "https://issuer.example/certs", "contracts", "contract-workspace")
    app = create_app(config, session_factory=sessions, token_verifier=StubTokenVerifier())
    try:
        with TestClient(app) as client:
            yield ContractWorkspace(client, sessions, storage, library.id, foreign_library.id, home.id, viewer.id)
    finally:
        engine.dispose()


def make_pdf(*pages):
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/Fi"): font,
        })})
        content = DecodedStreamObject()
        content.set_data(f"BT /Fi 14 Tf 60 700 Td ({text}) Tj ET".encode("ascii"))
        page.replace_contents(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def create_record(workspace, number, *, subject="editor", library=None):
    response = workspace.client.post("/api/contracts", headers=auth(subject), json={
        "library_id": str(library or workspace.library), "number": number,
        "title": f"合成合同 {number}", "kind": "procurement",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload(workspace, record, payload, fields=None, filename="contract.pdf", *, subject="editor"):
    response = workspace.client.post(
        f"/api/contracts/{record}/versions", headers=auth(subject),
        files={"file": (filename, payload, "application/pdf")},
        data={"fields": json.dumps(fields or {}, ensure_ascii=False)},
    )
    assert response.status_code == 202, response.text
    return response.json()


def run_job(workspace, version, **kwargs):
    return DocumentWorker(workspace.sessions, workspace.storage, **kwargs).run(UUID(version["task"]["id"]))


def file_url(record, version):
    return f"/api/contracts/{record}/versions/{version['id']}/file"


@pytest.mark.parametrize(("clause", "expected"), (
    ("验收合格后的第二个工作日付清余款。", True),
    ("签收结算单并不意味着采购方确认本期付款期限。", False),
    ("发票送达不代表确认付款期限，但甲方须在服务验收后十日内付清合同款。", True),
))
def test_payment_recognition_separates_obligations_from_non_commitment(clause, expected):
    assert _has_payment_clause(clause) is expected


def test_upload_deduplicates_and_comparison_pins_the_exact_version_and_page(workspace):
    client = workspace.client
    record = create_record(workspace, "PO-001")
    original = make_pdf("Scope and parties", "Payment shall be due within 30 days after invoice.")
    fields = {"party_a": "A 公司", "party_b": "B 公司", "amount": "150.55", "currency": "CNY",
              "signed_on": "2026-01-01", "expires_on": "2027-01-01"}
    first = upload(workspace, record, original, fields)
    duplicate = upload(workspace, record, original, fields, filename="duplicate.pdf")
    assert first["id"] == duplicate["id"]
    assert first["task"]["id"] == duplicate["task"]["id"]
    assert len(list(workspace.storage.glob("*.pdf"))) == 1
    task_path = f"/api/contract-tasks/{first['task']['id']}"
    assert client.get(task_path, headers=auth()).json()["status"] == "queued"
    assert client.get(file_url(record, first), headers=auth("viewer")).status_code == 404
    assert run_job(workspace, first) == "succeeded"
    assert client.get(task_path, headers=auth()).json()["stage"] == "ready"

    revised = make_pdf("Payment shall be due within 15 days after invoice.")
    second = upload(workspace, record, revised, fields)
    assert second["number"] == 2
    assert run_job(workspace, second) == "succeeded"
    detail = client.get(f"/api/contracts/{record}", headers=auth("viewer")).json()
    assert detail["current_version_id"] == second["id"]
    assert [item["id"] for item in detail["versions"]] == [second["id"], first["id"]]

    result = client.post("/api/contracts/compare", headers=auth("viewer"), json={
        "question": "比较与 A 公司签订的合同付款期限",
    })
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["count"] == 1, body
    row = body["rows"][0]
    assert row["version_id"] == second["id"]
    assert row["status"] == "evidence"
    assert row["evidence"][0]["page"] == 1 and "15 days" in row["evidence"][0]["text"]

    historical = client.post("/api/contracts/compare", headers=auth("viewer"), json={
        "question": "付款期限", "contract_ids": [record], "version_id": first["id"],
    }).json()["rows"][0]
    assert historical["version_id"] == first["id"]
    assert historical["evidence"][0]["page"] == 2 and "30 days" in historical["evidence"][0]["text"]
    pdf = client.get(file_url(record, first), headers=auth("viewer"))
    assert pdf.status_code == 200 and pdf.content == original
    assert pdf.headers["content-type"] == "application/pdf"
    assert "no-store" in pdf.headers["cache-control"]

    filtered = client.get("/api/contracts", headers=auth("viewer"), params={
        "party": "A公司", "minimum_amount": "150.55", "currency": "CNY",
        "expires_from": "2027-01-01", "expires_to": "2027-01-01",
    }).json()
    assert [item["id"] for item in filtered["items"]] == [record]
    assert client.get("/api/contracts", headers=auth(), params={"minimum_amount": 1}).status_code == 422
    assert client.get("/api/contracts", headers=auth(), params={"currency": "USD"}).json()["total"] == 0


@pytest.mark.parametrize(("question", "topic", "old_clause", "current_clause"), (
    ("付款期限", "payment", "Payment is due within 30 days after invoice.", "Payment is due within 45 days after invoice."),
    ("续约期限", "renewal", "This contract will automatically renew for 30 days.", "This contract will automatically renew for 45 days."),
))
def test_route_uses_only_verified_index_generations_and_reports_actual_fusion(
    workspace, question, topic, old_clause, current_clause,
):
    record = create_record(workspace, "HYBRID")
    previous = upload(workspace, record, make_pdf(old_clause))
    current = upload(workspace, record, make_pdf(current_clause))
    for version in (previous, current):
        assert run_job(workspace, version) == "succeeded"

    version_id = UUID(previous["id"])
    generation = "a" * 32
    with workspace.sessions() as db:
        chunk_id = db.scalar(select(ContractChunk.id).where(ContractChunk.version_id == version_id))
    row = {"chunk_id": chunk_id, "tenant_id": str(workspace.tenant),
           "knowledge_base_id": str(workspace.library), "generation": generation,
           "document_id": str(version_id), "distance": 0.9}
    calls, rank_calls = [], []

    class VectorService:
        vector_store = None
        hits = [row]

        def is_ready(self, version):
            return version.id == version_id

        def generation(self, version):
            assert version.id == version_id
            return generation

        def embed_query(self, question):
            calls.append("embed")
            return [1.0] + [0.0] * 1023

        def search(self, *, scope, generations, vector, limit):
            calls.append("search")
            assert scope.tenant_id == workspace.tenant and generations == [generation]
            return self.hits

    class Reranker(BaseReranker):
        def rerank(self, *, query, documents, top_n):
            rank_calls.extend(documents)
            return [RerankResult(0, 1.0)]

    service = VectorService()
    service.vector_store = service
    workspace.client.app.state.contract_vectors = service
    workspace.client.app.state.contract_reranker = Reranker()
    query = {"question": question, "contract_ids": [record]}
    current_result = workspace.client.post("/api/contracts/compare", headers=auth("viewer"), json=query).json()
    assert current_result["scope"]["topic"] == topic
    current_row = current_result["rows"][0]
    assert current_row["retrieval_mode"] == "lexical" and calls == []
    assert current_row["version_id"] == current["id"] and any("45 days" in text for text in rank_calls)

    query["version_id"] = previous["id"]
    historical = workspace.client.post("/api/contracts/compare", headers=auth("viewer"), json=query).json()["rows"][0]
    assert historical["retrieval_mode"] == "hybrid" and calls == ["embed", "search"]
    assert "30 days" in historical["evidence"][0]["text"]

    service.hits = [{**row, "knowledge_base_id": str(workspace.foreign_library)}]
    rejected_hit = workspace.client.post("/api/contracts/compare", headers=auth("viewer"), json=query).json()["rows"][0]
    assert rejected_hit["retrieval_mode"] == "lexical"
    assert "30 days" in rejected_hit["evidence"][0]["text"]


def test_comparison_reports_missing_evidence_and_preserves_authorization_after_revocation(workspace):
    client = workspace.client
    assert client.get("/api/contracts").status_code == 401
    assert client.get("/api/contracts", headers=auth("invalid")).status_code == 401
    assert client.post("/api/contracts", headers=auth("viewer"), json={
        "library_id": str(workspace.library), "title": "No rights", "number": "DENIED", "kind": "service",
    }).status_code == 404
    no_evidence = create_record(workspace, "EMPTY")
    version = upload(workspace, no_evidence, make_pdf("This contract describes service scope only."))
    assert run_job(workspace, version) == "succeeded"
    pending = create_record(workspace, "PENDING")
    foreign = create_record(workspace, "EMPTY", subject="outsider", library=workspace.foreign_library)

    comparison = {"question": "付款条件", "contract_ids": [pending, foreign, no_evidence]}
    result = client.post("/api/contracts/compare", headers=auth("viewer"), json=comparison).json()
    assert result["count"] == 2
    assert {row["contract_id"]: row["status"] for row in result["rows"]} == {
        no_evidence: "insufficient_evidence", pending: "not_ready",
    }
    assert client.get(f"/api/contracts/{no_evidence}", headers=auth("outsider")).status_code == 404
    assert client.get(file_url(no_evidence, version), headers=auth("outsider")).status_code == 404
    task_path = f"/api/contract-tasks/{version['task']['id']}"
    assert client.get(task_path, headers=auth("outsider")).status_code == 404

    with workspace.sessions.begin() as session:
        grant = session.get(KnowledgeBaseUserGrant, (workspace.tenant, workspace.library, workspace.viewer))
        session.delete(grant)
    assert client.get(f"/api/contracts/{no_evidence}", headers=auth("viewer")).status_code == 404
    assert client.get(file_url(no_evidence, version), headers=auth("viewer")).status_code == 404
    assert client.get(task_path, headers=auth("viewer")).status_code == 404
    assert client.get("/api/contracts", headers=auth("viewer")).json()["total"] == 0
    assert client.post("/api/contracts/compare", headers=auth("viewer"), json=comparison).json()["count"] == 0


def test_renewal_comparison_cites_the_selected_version_and_keeps_payment_separate(workspace, tmp_path):
    client = workspace.client
    company = "雾禾创新有限公司"
    historic_quote = "本合同到期不自动续约，继续合作须由双方另行签订书面协议。"
    automatic_quote = "如任何一方未在到期前30日发出书面不续约通知，本合同到期后自动续约一年。"
    conditional_quote = "乙方拟续签的，应于到期前60日提出书面申请，经双方书面同意后，合同续期六个月。"
    missed_quote = "合同服务只包含设备维护和报修响应。"
    payment_quote = "甲方应在收到发票后20日内完成付款。"

    def publish(record, tag, clause, *, subject="editor", party=company, historical=False):
        path = tmp_path / f"{tag}.pdf"
        pages = [["维修服务合同", "档案资料"], ["付款安排", payment_quote], ["期限约定", clause]]
        if historical:
            pages.insert(2, ["服务范围", "巡检周期按月确定。"])
        pdf(path, pages)
        content = path.read_bytes()
        version = upload(workspace, record, content, {"party_a": party, "party_b": "芝川工程有限公司"},
                         filename=path.name, subject=subject)
        assert run_job(workspace, version) == "succeeded"
        return version, content

    automatic = create_record(workspace, "RN-AUTO")
    first, first_pdf = publish(automatic, "rn-auto-v1", historic_quote, historical=True)
    current, _ = publish(automatic, "rn-auto-v2", automatic_quote)
    conditional = create_record(workspace, "RN-OPTION")
    option, _ = publish(conditional, "rn-option-v1", conditional_quote)
    missing = create_record(workspace, "RN-NONE")
    publish(missing, "rn-none-v1", missed_quote)
    near_name = create_record(workspace, "RN-NEAR")
    publish(near_name, "rn-near-v1", historic_quote, party="雾禾创新（杭州）有限公司")
    foreign = create_record(workspace, "RN-FOREIGN", subject="outsider", library=workspace.foreign_library)
    foreign_version, _ = publish(foreign, "rn-foreign-v1", automatic_quote, subject="outsider")

    def compare(payload):
        return client.post("/api/contracts/compare", headers=auth("viewer"), json=payload)

    question = f"查询与{company}签订的合同是否自动续约及提前多久书面通知。"
    response = compare({"question": question})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == {"topic": "renewal", "party": company}
    assert body["count"] == 3 and body["analysis_mode"] == "extractive"
    rows = {row["contract_id"]: row for row in body["rows"]}
    for record, version, quote in ((automatic, current, automatic_quote), (conditional, option, conditional_quote)):
        row = rows[record]
        quote = unicodedata.normalize("NFKC", quote)
        assert row["status"] == "evidence" and row["version_id"] == version["id"]
        citation = next(item for item in row["evidence"] if quote in item["text"])
        assert citation["page"] == 3
        assert row["summary"] == {"chunk_id": citation["chunk_id"], "text": quote}
    assert rows[missing]["status"] == "insufficient_evidence" and rows[missing]["summary"] is None

    historical = compare({"question": "是否自动续签", "contract_ids": [automatic], "version_id": first["id"]}).json()
    assert historical["scope"]["topic"] == "renewal"
    assert historical["rows"][0]["version_id"] == first["id"]
    assert historical["rows"][0]["summary"]["text"] == unicodedata.normalize("NFKC", historic_quote)
    assert historical["rows"][0]["evidence"][0]["page"] == 4
    assert client.get(file_url(automatic, first), headers=auth("viewer")).content == first_pdf
    assert compare({"question": "续约条件", "contract_ids": [automatic], "version_id": option["id"]}).status_code == 404
    foreign_query = {"question": "续约条件", "contract_ids": [foreign], "version_id": foreign_version["id"]}
    assert compare(foreign_query).status_code == 404
    assert compare({"question": "续约条件", "contract_ids": [foreign]}).json()["rows"] == []

    payment = compare({"question": "付款期限", "contract_ids": [automatic]}).json()
    assert payment["scope"]["topic"] == "payment"
    assert payment["rows"][0]["summary"]["text"] == payment_quote
    assert payment["rows"][0]["evidence"][0]["page"] == 2
    combined = compare({"question": "比较续约及付款期限", "contract_ids": [automatic]})
    assert combined.status_code == 200
    assert combined.json()["scope"]["topics"] == ["payment", "renewal"]


def test_company_comparison_returns_payment_and_breach_sources_with_a_private_trace(workspace, tmp_path):
    company = "长汀智能科技有限公司"
    first_payment = "甲方应在收到发票后30日内完成付款。"
    old_payment = "甲方应在收到发票后15日内完成付款。"
    penalty = "乙方逾期交货的，应于收到通知后五日内支付违约金。"
    late_payment_penalty = "甲方逾期付款的，甲方应支付违约金。"

    def publish(record, filename, clause, sanction, party=company, subject="editor"):
        path = tmp_path / f"{filename}.pdf"
        pdf(path, [["技术服务合同"], [clause], [sanction]])
        data = path.read_bytes()
        version = upload(workspace, record, data, {"party_a": party}, filename=path.name, subject=subject)
        assert run_job(workspace, version) == "succeeded"
        return version, data

    full = create_record(workspace, "PAIR-FULL")
    old, old_file = publish(full, "old", old_payment, penalty)
    current, current_file = publish(full, "current", first_payment, penalty)
    only_breach = create_record(workspace, "PAIR-BREACH")
    unpaid, unpaid_file = publish(only_breach, "penalty", "服务范围按附件执行。", late_payment_penalty)
    alias = create_record(workspace, "PAIR-ALIAS")
    publish(alias, "alias", first_payment, penalty, party="长汀智能科技（苏州）有限公司")
    foreign = create_record(workspace, "PAIR-FOREIGN", subject="outsider", library=workspace.foreign_library)
    publish(foreign, "foreign", first_payment, penalty, subject="outsider")

    client = workspace.client
    question = f"找出与{company}签订的所有合同，比较付款期限和违约责任。"
    response = client.post("/api/contracts/compare", headers=auth("viewer"), json={"question": question})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["scope"]["topics"] == ["payment", "breach"] and report["scope"]["party"] == company
    assert report["count"] == 2 and report["next_offset"] is None
    rows = {row["contract_id"]: row for row in report["rows"]}
    assert set(rows) == {full, only_breach}
    for record, version, original, expected in (
        (full, current, current_file, (("payment", 2, first_payment), ("breach", 3, penalty))),
        (only_breach, unpaid, unpaid_file, (("payment", None, None), ("breach", 3, late_payment_penalty))),
    ):
        assert rows[record]["version_id"] == version["id"]
        for result, (topic, page, quote) in zip(rows[record]["topics"], expected, strict=True):
            assert result["topic"] == topic
            if quote is None:
                assert (result["status"], result["summary"], result["evidence"]) == ("insufficient_evidence", None, [])
                continue
            quote = unicodedata.normalize("NFKC", quote)
            assert result["summary"]["text"] == quote
            citation, = result["evidence"]
            assert citation["page"] == page and quote in citation["text"]
            assert result["clauses"][0]["source"]["chunk_id"] == citation["chunk_id"]
        assert client.get(file_url(record, version), headers=auth("viewer")).content == original

    history = client.post("/api/contracts/compare", headers=auth("viewer"), json={
        "question": question, "contract_ids": [full], "version_id": old["id"],
    }).json()
    assert history["rows"][0]["topics"][0]["summary"]["text"] == old_payment
    assert client.get(file_url(full, old), headers=auth("viewer")).content == old_file

    trace_url = f"/api/contract-query-traces/{report['trace_id']}"
    trace = client.get(trace_url, headers=auth("viewer")).json()
    assert trace["result_count"] == 2 and trace["topics"] == ["payment", "breach"]
    assert {item["contract_id"] for item in trace["contracts"]} == {full, only_breach}
    assert question not in json.dumps(trace, ensure_ascii=False)
    for subject in ("editor", "outsider"):
        assert client.get(trace_url, headers=auth(subject)).status_code == 404
    with workspace.sessions.begin() as session:
        grant = session.scalar(select(KnowledgeBaseUserGrant).where(KnowledgeBaseUserGrant.user_id == workspace.viewer))
        session.delete(grant)
    assert client.get(trace_url, headers=auth("viewer")).status_code == 404


def test_extraction_review_promotes_only_confirmed_values_and_keeps_the_source(workspace, tmp_path):
    client = workspace.client
    record = create_record(workspace, "REVIEW-1")
    fixture = tmp_path / "review.pdf"
    pdf(fixture, [["采购合同", "甲方：海石技术有限公司", "乙方：同港商贸有限公司", "合同金额：55万元", "币种：人民币"],
                  ["甲方应在验收合格后30日内付款。"]])
    raw = fixture.read_bytes()
    version = upload(workspace, record, raw)
    url = f"/api/contracts/{record}/versions/{version['id']}/structured"
    assert client.get(url, headers=auth()).status_code == 404
    assert run_job(workspace, version) == "succeeded"
    initial = client.get(url, headers=auth("viewer")).json()
    assert initial["current_values"]["amount"] is None and initial["current_values"]["party_a"] is None
    assert initial["clauses"][0]["period"] == 30 and initial["clauses"][0]["source"]["page"] == 2

    def review(field, action, *, value=None, subject="editor"):
        item, = initial["fields"][field]
        payload = {"field": field, "candidate_id": item["id"], "action": action}
        if value is not None:
            payload["value"] = value
        return client.post(f"{url}/reviews", headers=auth(subject), json=payload)

    assert review("currency", "confirm", subject="viewer").status_code == 404
    assert review("amount", "confirm").status_code == 422
    assert review("currency", "confirm").status_code == 200
    assert review("amount", "confirm").json()["current_values"]["amount"] == "550000.00"
    corrected = review("amount", "correct", value="600000.00").json()
    assert corrected["current_values"]["amount"] == "600000.00"
    assert corrected["reviews"]["amount"]["action"] == "correct"
    rejected = review("party_a", "reject").json()
    assert rejected["current_values"]["party_a"] is None and rejected["reviews"]["party_a"]["action"] == "reject"
    assert client.get(file_url(record, version), headers=auth("viewer")).content == raw

    with workspace.sessions() as session:
        stored = session.get(ContractExtraction, UUID(version["id"]))
        assert stored.data["fields"]["amount"] == initial["fields"]["amount"]
        history = session.scalars(select(ContractFieldReview).where(ContractFieldReview.field == "amount")
                                  .order_by(ContractFieldReview.created_at)).all()
        assert [(row.action, row.previous_value, row.value) for row in history] == [
            ("confirm", None, "550000.00"), ("correct", "550000.00", "600000.00"),
        ]
        assert all(row.candidate["source"]["page"] == 1 and row.extraction_version == initial["schema_version"]
                   for row in history)


def test_natural_amount_filters_use_prompt_currency_boundaries_and_sql_pagination(workspace):
    client = workspace.client
    all_target_ids = set()
    for index, amount, currency in [(0, "500000", "CNY"), (1, "600000", "USD")]:
        record = create_record(workspace, f"MONEY-{index}")
        version = upload(workspace, record, make_pdf("Payment is due within fifteen days."),
                         {"amount": amount, "currency": currency})
        assert run_job(workspace, version) == "succeeded"
    for index in range(21):
        record = create_record(workspace, f"MONEY-HIGH-{index}")
        all_target_ids.add(record)
        version = upload(workspace, record, make_pdf("Payment is due within fifteen days."),
                         {"amount": "500000.01", "currency": "CNY"})
        assert run_job(workspace, version) == "succeeded"

    def directory(**filters):
        return client.post("/api/contracts/compare", headers=auth("viewer"), json={
            "question": "查找合同金额超过50万元的合同", **filters,
        })

    first = directory().json()
    second = directory(offset=first["next_offset"]).json()
    assert first["scope"]["mode"] == "directory" and first["scope"]["filters"]["minimum_inclusive"] is False
    assert first["count"] == second["count"] == 21 and first["next_offset"] == 20 and second["next_offset"] is None
    assert {item["contract_id"] for item in first["rows"] + second["rows"]} == all_target_ids
    assert directory(currency="USD").status_code == 422


def test_version_diff_pins_two_ready_versions_and_requires_scope(workspace, tmp_path):
    client = workspace.client
    record = create_record(workspace, "DIFF-1")
    other = create_record(workspace, "DIFF-2")
    versions = []
    for tag, record_id, clause, ready in (
        ("v1", record, "服务周期为六个月。", True),
        ("v2", record, "服务周期为十二个月。", True),
        ("v3", record, "服务周期为十五个月。", False),
        ("other", other, "服务周期为九个月。", True),
    ):
        source = tmp_path / f"{tag}.pdf"
        pdf(source, [["服务合同。"], [clause]])
        version = upload(workspace, record_id, source.read_bytes(), filename=source.name)
        if ready:
            assert run_job(workspace, version) == "succeeded"
        versions.append(version)
    old, new, pending, unrelated = versions

    def compare(old_id, new_id, subject="viewer"):
        return client.get(f"/api/contracts/{record}/version-diff", headers=auth(subject),
                          params={"old_version_id": old_id, "new_version_id": new_id})

    response = compare(old["id"], new["id"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["counts"] == {"added": 0, "removed": 0, "modified": 1}
    assert result["old_version_id"] == old["id"] and result["new_version_id"] == new["id"]
    change = result["changes"][0]
    for side, version, target in (("old", old, "六个月"), ("new", new, "十二个月")):
        reference = change[side][0]
        assert reference["page"] == 2 and target in reference["text"]
        with workspace.sessions() as session:
            assert session.get(ContractChunk, reference["chunk_id"]).version_id == UUID(version["id"])
    assert compare(new["id"], new["id"]).status_code == 422
    assert compare(old["id"], pending["id"]).status_code == 404
    assert compare(old["id"], unrelated["id"]).status_code == 404
    assert compare(old["id"], new["id"], "outsider").status_code == 404


def test_docx_upload_and_payment_links_to_table_source(workspace):
    client = workspace.client
    record = create_record(workspace, "DOCX-SOURCE")
    word = WordDocument()
    word.add_heading("支付条件", level=1)
    word.add_paragraph("服务范围按附件执行。")
    word.add_table(rows=1, cols=1).cell(0, 0).text = "甲方应在收到发票后35日内完成付款。"
    output = BytesIO()
    word.save(output)
    original = output.getvalue()
    first = upload(workspace, record, original, filename="付款合同.docx")
    assert first["file_format"] == "docx"
    assert client.get(file_url(record, first), headers=auth("viewer")).status_code == 404
    assert run_job(workspace, first) == "succeeded"
    downloaded = client.get(file_url(record, first), headers=auth("viewer"))
    assert downloaded.content == original and downloaded.headers["content-disposition"].startswith("attachment")
    assert downloaded.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    response = client.post("/api/contracts/compare", headers=auth("viewer"),
                           json={"question": "付款期限", "contract_ids": [record]})
    source = response.json()["rows"][0]["evidence"][0]
    assert source["page"] is None and source["source_kind"] == "docx"
    assert source["source_anchor"] == {"kind": "table_row", "table": 1, "row": 1, "section": ["支付条件"]}
    assert "35日" in source["text"]
    word.tables[0].cell(0, 0).text = "甲方应在收到发票后50日内完成付款。"
    changed = BytesIO()
    word.save(changed)
    second = upload(workspace, record, changed.getvalue(), filename="付款合同2.docx")
    assert run_job(workspace, second) == "succeeded"
    delta = client.get(f"/api/contracts/{record}/version-diff", headers=auth("viewer"),
                       params={"old_version_id": first["id"], "new_version_id": second["id"]}).json()
    pair, = delta["term_changes"]
    assert pair["topic"] == "payment" and "period" in pair["fields"]
    assert pair["old"]["period"] == 35 and pair["new"]["period"] == 50
    assert delta["changes"][0]["new"][-1]["source_anchor"] == source["source_anchor"]


def test_only_editor_can_review_scan_and_corrected_text_publishes(workspace):
    client = workspace.client
    record = create_record(workspace, "OCR-REVIEW")
    old = upload(workspace, record, make_pdf("Payment is due within 30 days after invoice."))
    assert run_job(workspace, old) == "succeeded"
    scan = upload(workspace, record, make_pdf("Sample inherited original scan fixture."), filename="scan.pdf")

    def candidate(_):
        return [Document(page_content="乙方收到发票后十五日内付款。", metadata={
            "page": 1, "source_kind": "pdf_ocr", "ocr_confidence": 61.0,
        })]

    assert run_job(workspace, scan, parser=candidate) == "awaiting_review"
    url = f"/api/contracts/{record}/versions/{scan['id']}/ocr-review"
    assert client.get(url, headers=auth("viewer")).status_code == 404
    assert client.get(file_url(record, scan), headers=auth("viewer")).status_code == 404
    assert client.get(url, headers=auth()).json()["pages"] == [
        {"page": 1, "text": "乙方收到发票后十五日内付款。", "confidence": 61.0},
    ]
    edited = {"page": 1, "text": "乙方应在收到发票后三十五日内完成付款。"}
    assert client.post(url, headers=auth(), json={"pages": [edited, edited]}).status_code == 422
    assert client.post(url, headers=auth("viewer"), json={"pages": [edited]}).status_code == 404
    accepted = client.post(url, headers=auth(), json={"pages": [edited]})
    assert accepted.status_code == 202 and accepted.json()["ocr_reviewed_at"]
    assert client.post(url, headers=auth(), json={"pages": [edited]}).status_code == 409
    assert client.get(f"/api/contracts/{record}", headers=auth("viewer")).json()["current_version_id"] == old["id"]
    assert run_job(workspace, scan) == "succeeded"
    response = client.post("/api/contracts/compare", headers=auth("viewer"),
                           json={"question": "付款期限", "contract_ids": [record]})
    row = response.json()["rows"][0]
    assert row["version_id"] == scan["id"]
    source = row["evidence"][0]
    assert source["source_kind"] == "pdf_ocr" and source["page"] == 1 and "三十五日" in source["text"]
    result = client.get(f"/api/contracts/{record}/version-diff", headers=auth("viewer"),
                        params={"old_version_id": old["id"], "new_version_id": scan["id"]})
    assert result.status_code == 200 and result.json()["includes_reviewed_ocr"]
    target = result.json()["changes"][0]["new"][0]
    assert target["source_kind"] == "pdf_ocr" and target["page"] == 1 and "三十五日" in target["text"]


def test_failed_version_retains_current_and_can_be_retried_by_editor(workspace):
    client = workspace.client
    record = create_record(workspace, "RETRY")
    previous = upload(workspace, record, make_pdf("Payment due after 20 days."))
    assert run_job(workspace, previous) == "succeeded"
    latest = upload(workspace, record, make_pdf("Payment due after 10 days."))

    def fail(_path):
        raise RejectedDocument("测试失败")

    assert run_job(workspace, latest, parser=fail) == "failed"
    assert client.get(f"/api/contracts/{record}", headers=auth()).json()["current_version_id"] == previous["id"]
    retry_url = f"/api/contract-tasks/{latest['task']['id']}/retry"
    assert client.post(retry_url, headers=auth("viewer")).status_code == 404
    retry = client.post(retry_url, headers=auth())
    assert retry.status_code == 202 and retry.json()["status"] == "queued"
    assert client.post(retry_url, headers=auth()).status_code == 409
    assert run_job(workspace, latest) == "succeeded"
    assert client.get(f"/api/contracts/{record}", headers=auth()).json()["current_version_id"] == latest["id"]

def test_full_text_exact_scope_history_and_trace(workspace):
    record = create_record(workspace, "FREE-01")
    one = upload(workspace, record, make_pdf("Old warranty clause", "Shipping costs paid by seller."),
                 {"party_a": "合成甲方"})
    assert run_job(workspace, one) == "succeeded"
    two = upload(workspace, record, make_pdf("New warranty clause", "Third party insurance"),
                 {"party_a": "合成甲方"})
    assert run_job(workspace, two) == "succeeded"
    path = "/api/contracts/full-text"

    def search(text, **kw):
        response = workspace.client.post(path, headers=auth("viewer"), json={"question": text, **kw})
        assert response.status_code == 200, response.text
        return response.json()

    assert search("shipping costs")["count"] == 0
    assert search("warranty", party="其他甲方")["count"] == 0
    assert search("%")["count"] == search("_")["count"] == 0
    found = search("WARRANTY", party="合成甲方")
    assert found["count"] == 1
    assert found["rows"][0]["version_id"] == two["id"]
    assert found["rows"][0]["context"] == []
    pinned = {"contract_ids": [record], "version_id": one["id"]}
    historical = search("shipping costs", **pinned)
    hit = historical["rows"][0]["evidence"][0]
    assert "Shipping costs" in hit["text"] and hit["page"] == 2
    trace = "/api/contract-query-traces/" + historical["trace_id"]
    proof = workspace.client.get(trace, headers=auth("viewer")).json()
    assert proof["contracts"][0]["results"][0]["citations"][0]["chunk_id"] == hit["chunk_id"]
    assert "Shipping costs" not in str(proof)
    assert workspace.client.get(trace, headers=auth("editor")).status_code == 404
    assert workspace.client.post(path, headers=auth("outsider"), json={"question": "shipping", **pinned}).status_code == 404
    assert workspace.client.post(path, headers=auth("outsider"), json={"question": "warranty"}).json()["count"] == 0
    with workspace.sessions.begin() as session:
        session.delete(session.scalar(select(KnowledgeBaseUserGrant).where(KnowledgeBaseUserGrant.user_id == workspace.viewer)))
    assert workspace.client.get(trace, headers=auth("viewer")).status_code == 404
    assert search("warranty")["count"] == 0


def test_full_text_context_is_grounded_and_paginated(workspace):
    record = create_record(workspace, "FREE-02")
    one = upload(workspace, record, make_pdf("Scope of warranty"))
    assert run_job(workspace, one) == "succeeded"
    with workspace.sessions.begin() as db:
        for n in range(2, 23):
            db.add(ContractChunk(id=f"{n:064x}", version_id=UUID(one["id"]), tenant_id=workspace.tenant,
                                 knowledge_base_id=workspace.library, ordinal=n, page=1, text=f"Warranty part {n}",
                                 source_kind="pdf_text"))
    path = "/api/contracts/full-text"
    result = workspace.client.post(path, headers=auth(), json={"question": "Warranty part"}).json()
    assert result["count"] == 21 and len(result["rows"]) == result["next_offset"] == 20
    assert result["rows"][1]["context"][0]["text"] == "Warranty part 2"
    assert result["rows"][1]["context"][1]["text"] == "Warranty part 4"
    trace = workspace.client.get("/api/contract-query-traces/" + result["trace_id"], headers=auth()).json()
    assert trace["contracts"][1]["results"][0]["context_chunk_ids"] == [f"{2:064x}", f"{4:064x}"]
    last = workspace.client.post(path, headers=auth(), json={"question": "Warranty part", "offset": 20}).json()
    assert len(last["rows"]) == 1 and last["next_offset"] is None
    assert last["rows"][0]["evidence"][0]["text"] == "Warranty part 22"


def test_sql_terms_exclude_unreviewed_reject_stale_and_pin_history(workspace, tmp_path):
    client = workspace.client
    record = create_record(workspace, "TERM-1")
    fixture = tmp_path / "terms.pdf"
    pdf(fixture, [["软件许可合同", "合同编号：NEW-01"], ["甲方应于验收后45日内支付合同款。"],
                  ["本合同期满后自动续约一年。"], ["乙方违约应每日按合同金额的千分之一支付违约金。"]])
    version = upload(workspace, record, fixture.read_bytes(),
                     fields={"party_a": "远帆公司", "amount": "650000", "currency": "CNY"})
    assert run_job(workspace, version) == "succeeded"
    path = f"/api/contracts/{record}/versions/{version['id']}/structured"
    initial = client.get(path, headers=auth()).json()
    clauses = {c["topic"]: c for c in initial["clauses"]}
    question = "找出与远帆公司签订的合同中，付款期限超过30天、合同金额超过50万元且包含自动续约条款的合同"
    def query(q=question, subject="viewer", **kw):
        response = client.post("/api/contracts/compare", headers=auth(subject), json={"question": q, **kw})
        assert response.status_code == 200, response.text
        return response.json()
    def change(topic, action="confirm", subject="editor", **kw):
        return client.post(path + "/clauses", headers=auth(subject), json={
            "candidate_id": clauses[topic]["id"], "action": action, **kw})
    assert query()["count"] == 0
    assert change("payment", subject="viewer").status_code == 404
    assert change("renewal").status_code == 200
    assert query()["count"] == 0
    confirmation = change("payment")
    assert confirmation.status_code == 200, confirmation.text
    assert change("payment").status_code == 409
    reviewed = confirmation.json()["clause_reviews"][clauses["payment"]["id"]]
    assert query()["rows"][0]["contract_id"] == record
    assert query("按付款期限从长到短排序")["count"] == 1
    assert query("付款期限超过30个工作日的合同")["count"] == 0
    assert query(subject="outsider")["count"] == 0
    assert change("breach").status_code == 200
    assert query("违约金每日千分之一以上的合同")["count"] == 1
    assert query("违约金超过0.1%的合同")["count"] == 0
    for field in ("kind", "number"):
        item = initial["fields"][field][0]
        r = client.post(path + "/reviews", headers=auth(), json={"candidate_id": item["id"], "field": field})
        assert r.status_code == 200 and r.json()["current_values"][field] == item["value"]
    second = upload(workspace, record, make_pdf("New text"))
    assert run_job(workspace, second) == "succeeded"
    assert query()["count"] == 0
    pinned = {"contract_ids": [record], "version_id": version["id"]}
    assert query(**pinned)["count"] == 1
    assert change("payment", "correct", previous_review=reviewed["id"], correction={"period": 30}).status_code == 422
    corrected = change("payment", "correct", previous_review=reviewed["id"],
                       correction={"period": 30, "period_unit": "day"})
    assert corrected.status_code == 200
    assert query(**pinned)["count"] == 0
    assert query("付款期限至少30天", **pinned)["rows"][0]["reviewed_terms"][0]["clause"]["period"] == 30
    latest = corrected.json()["clause_reviews"][clauses["payment"]["id"]]
    assert change("payment", "reject", previous_review=latest["id"]).status_code == 200
    assert query("付款期限至少30天", **pinned)["count"] == 0


def test_parent_uses_only_same_page_of_authorized_version(workspace):
    record = create_record(workspace, "PAGE-1")
    version = upload(workspace, record, make_pdf("Original page text", "Other page"))
    assert run_job(workspace, version) == "succeeded"
    with workspace.sessions.begin() as db:
        first = db.scalar(select(ContractChunk.id).where(ContractChunk.page == 1))
    path = f"/api/contracts/{record}/versions/{version['id']}/context/{first}"
    payload = workspace.client.get(path, headers=auth("viewer")).json()
    assert payload["count"] == 1 and payload["items"][0]["matched"]
    assert "Other page" not in str(payload)
    assert workspace.client.get(path, headers=auth("outsider")).status_code == 404
    assert workspace.client.get(path + "wrong", headers=auth()).status_code == 404


def test_analysis_followup_totals_evidence_and_changed_version(workspace, tmp_path):
    client = workspace.client
    party = "山泉设备有限公司"
    records = []
    for index, (amount, currency) in enumerate([("1234.10", "CNY"), ("232.12", "CNY"), ("980", "EUR")]):
        record = create_record(workspace, f"ST-{index}")
        records.append(record)
        fixture = tmp_path / f"case{index}.pdf"
        pdf(fixture, [["甲方：山泉设备有限公司"], [f"甲方应在收到发票后{10+index}日内支付合同款。"],
                      ["到期后不自动续约。" if index != 2 else "项目文档由双方留存。"]])
        version = upload(workspace, record, fixture.read_bytes(), fields={"party_a": party, "amount": amount, "currency": currency})
        assert run_job(workspace, version) == "succeeded"
    path = "/api/contracts/analyze"
    def query(q, subject="viewer", expected=200, **args):
        r = client.post(path, headers=auth(subject), json={"question": q, **args})
        assert r.status_code == expected, r.text
        return r.json()
    initial = query("统计山泉设备有限公司的所有采购合同总金额，比较付款期限与续约条款")
    assert initial["count"] == 3
    result = initial["analysis"]
    assert result["totals"]["groups"] == [
        {"currency": "CNY", "count": 2, "amount": "1466.22"}, {"currency": "EUR", "count": 1, "amount": "980.00"}]
    assert result["coverage"] == [{"topic": "payment", "count": 3}, {"topic": "renewal", "count": 2}]
    assert len(result["citations"]) == len(result["parents"]) == 5 and len(result["missing"]) == 1
    assert any(s["tool"] == "supplemental_search" for s in result["steps"])
    assert all(q["chunk_id"] and q["page"] in (2, 3) for q in result["citations"])
    trace_id = initial["trace_id"]
    traced = client.get("/api/contract-query-traces/" + trace_id, headers=auth("viewer")).json()
    assert "发票" not in str(traced) and "山泉" not in str(traced)
    assert traced["mode"] == "analysis" and traced["steps"][-1]["tool"] == "validate"
    query("比较违约责任", subject="editor", expected=404, previous_trace_id=trace_id)
    query("比较违约责任", subject="outsider", expected=404, previous_trace_id=trace_id)
    query("比较违约责任", expected=422, previous_trace_id=trace_id, contract_ids=records[:1])
    assert query("其中的违约责任呢？", previous_trace_id=trace_id)["count"] == 3
    next_version = upload(workspace, records[0], make_pdf("New payment due within 18 days"))
    assert run_job(workspace, next_version) == "succeeded"
    query("比较当前付款期限", previous_trace_id=trace_id, expected=409)
    diff = query("本合同付款版本变化", contract_ids=records[:1])
    assert diff["analysis"]["changes"][0]["from"] == 1
    with workspace.sessions.begin() as session:
        session.delete(session.scalar(select(KnowledgeBaseUserGrant).where(KnowledgeBaseUserGrant.user_id == workspace.viewer)))
    assert client.get("/api/contract-query-traces/" + trace_id, headers=auth("viewer")).status_code == 404


def test_analysis_model_cannot_change_numbers_or_omit_sources(workspace):
    client = workspace.client
    record = create_record(workspace, "ST-2")
    version = upload(workspace, record, make_pdf("The buyer shall pay within 17 days."))
    assert run_job(workspace, version) == "succeeded"

    class Local:
        change = False

        def draft(self, question, choices, timeout):
            assert timeout <= 25 and len(choices) == 1
            quote = choices[1][0]
            return {"lines": [{"citation": 1, "sentence": quote.replace("17", "71") if self.change else quote}]}

    client.app.state.synthesis = Local()
    def query():
        r = client.post("/api/contracts/analyze", headers=auth(), json={"question": "付款期限", "generate": True})
        assert r.status_code == 200
        return r.json()["analysis"]
    assert query()["model"] == "verified"
    client.app.state.synthesis.change = True
    rejected = query()
    assert rejected["model"] == "rejected" and not rejected["lines"]
    assert "17 days" in rejected["citations"][0]["text"]


def test_analysis_rechecks_revocation_inside_generation(workspace):
    record = create_record(workspace, "ST-3")
    version = upload(workspace, record, make_pdf("The buyer shall pay within 19 days."))
    assert run_job(workspace, version) == "succeeded"

    class Revoke:
        def draft(self, question, choices, timeout):
            with workspace.sessions.begin() as session:
                session.delete(session.scalar(select(KnowledgeBaseUserGrant).where(
                    KnowledgeBaseUserGrant.user_id == workspace.viewer)))
            return {"lines": [{"citation": 1, "sentence": choices[1][0]}]}

    workspace.client.app.state.synthesis = Revoke()
    response = workspace.client.post("/api/contracts/analyze", headers=auth("viewer"), json={
        "question": "付款期限", "generate": True,
    })
    assert response.status_code == 404 and "19 days" not in response.text


def test_lease_renewal_preserves_application_and_automatic_extension_wording(workspace, tmp_path):
    quotes = [
        "服务期限届满，如双方均未书面提出异议，本协议自动延长一年。",
        "租期届满拟续租的，承租方应提前两个月提出书面申请。",
        "甲方负责收取后续租金，交货期限自动延长一年。",
    ]
    versions = {}
    for index, quote in enumerate(quotes):
        record = create_record(workspace, f"LEASE-{index}")
        path = tmp_path / f"lease-{index}.pdf"
        pdf(path, [["场地租赁合同"], ["合同约定", quote]])
        version = upload(workspace, record, path.read_bytes(), {"party_a": "云桦科技有限公司"}, filename=path.name)
        assert run_job(workspace, version) == "succeeded"
        versions[record] = version["id"]
    response = workspace.client.post("/api/contracts/compare", headers=auth("viewer"), json={
        "question": "哪些租赁合同约定了续租？", "contract_ids": list(versions),
    })
    assert response.status_code == 200, response.text
    assert response.json()["scope"]["topic"] == "renewal"
    rows = {row["contract_id"]: row for row in response.json()["rows"]}
    for index, (record, version_id) in enumerate(versions.items()):
        row = rows[record]
        assert row["version_id"] == version_id
        if index == 2:
            assert row["status"] == "insufficient_evidence" and row["summary"] is None
            continue
        quote = unicodedata.normalize("NFKC", quotes[index])
        assert row["status"] == "evidence" and row["summary"]["text"] == quote
        assert any(citation["page"] == 2 and quote in citation["text"] and
                   citation["chunk_id"] == row["summary"]["chunk_id"] for citation in row["evidence"])
