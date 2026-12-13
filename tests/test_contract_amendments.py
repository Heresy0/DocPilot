from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from backend.app.contracts.models import ContractAmendment, ContractAudit, ContractChunk
from backend.app.db.models import KnowledgeBase, KnowledgeBaseUserGrant, User
from test_contract_api import auth, create_record, file_url, make_pdf, run_job, upload, workspace


def grant(workspace, library, subject, permission):
    with workspace.sessions.begin() as session:
        user = session.scalar(select(User).where(User.external_subject == subject))
        session.merge(KnowledgeBaseUserGrant(tenant_id=user.tenant_id, knowledge_base_id=library,
                                            user_id=user.id, permission=permission))


def published(workspace, record, *pages, subject="editor"):
    original = make_pdf(*pages)
    version = upload(workspace, record, original, subject=subject)
    assert run_job(workspace, version) == "succeeded"
    return version, original


def chunk_page(workspace, record, version, *, subject="editor", query=""):
    return workspace.client.get(f"/api/contracts/{record}/versions/{version['id']}/chunks{query}", headers=auth(subject))


@pytest.fixture
def documents(workspace):
    with workspace.sessions.begin() as session:
        restricted = KnowledgeBase(tenant_id=workspace.tenant, name="限定补充协议库", visibility="restricted")
        session.add(restricted)
        session.flush()
    grant(workspace, restricted.id, "editor", "editor")
    base = create_record(workspace, "PRIMARY-001")
    prior, prior_file = published(workspace, base, "Scope of the agreement", "Payment is due within 30 days of invoice.")
    current, _ = published(workspace, base, "Payment is due within 40 days of invoice.")
    amendment = create_record(workspace, "SUPP-001", library=restricted.id)
    supplement, support_file = published(workspace, amendment, "Payment for lot A is due within 15 days of invoice.")
    base_source = chunk_page(workspace, base, prior, query="?limit=1&offset=1").json()
    assert base_source["total"] == 2 and base_source["items"][0]["page"] == 2
    amend_source = chunk_page(workspace, amendment, supplement).json()["items"][0]
    payload = {"base_version_id": prior["id"], "base_chunk_id": base_source["items"][0]["chunk_id"],
               "amendment_contract_id": amendment, "amendment_version_id": supplement["id"],
               "amendment_chunk_id": amend_source["chunk_id"], "topic": "payment", "scope_note": "仅适用 A 批次"}
    return base, prior, current, prior_file, amendment, supplement, support_file, restricted.id, payload


def test_links_require_both_libraries_and_compare_only_the_exact_version_and_topic(workspace, documents):
    base, prior, current, prior_file, amendment, supplement, support_file, restricted, payload = documents
    client = workspace.client
    base_path, amendment_path = f"/api/contracts/{base}/amendments", f"/api/contracts/{amendment}/amendments"
    grant(workspace, restricted, "editor", "viewer")
    denied = client.post(base_path, json=payload, headers=auth())
    unknown = client.post(base_path, json=dict(payload, amendment_contract_id=str(uuid4())), headers=auth())
    assert denied.status_code == unknown.status_code == 404
    assert denied.json() == unknown.json()
    grant(workspace, restricted, "editor", "editor")

    response = client.post(base_path, json=payload, headers=auth())
    assert response.status_code == 201, response.text
    link = response.json()
    assert link["editable"] and link["base"]["version_id"] == prior["id"] and link["base"]["page"] == 2
    assert link["base"]["chunk_id"] == payload["base_chunk_id"]
    assert link["amendment"]["contract_id"] == amendment and link["amendment"]["version_id"] == supplement["id"]
    assert link["amendment"]["page"] == 1 and "lot A" in link["amendment"]["text"]
    assert client.get(amendment_path, headers=auth()).json() == {"total": 1, "items": [link]}
    assert client.get(base_path, headers=auth("viewer")).json() == {"total": 0, "items": []}
    assert client.get(amendment_path, headers=auth("viewer")).status_code == 404
    assert client.get(base_path, headers=auth("outsider")).status_code == 404
    assert chunk_page(workspace, amendment, supplement, subject="viewer").status_code == 404

    def compare(subject, *, version=None, question="比较付款期限"):
        query = {"contract_ids": [base], "question": question}
        if version:
            query["version_id"] = version["id"]
        response = client.post("/api/contracts/compare", json=query, headers=auth(subject))
        assert response.status_code == 200, response.text
        return response.json()["rows"][0]

    hidden = compare("viewer", version=prior)
    assert hidden["amendments"] == [] and "lot A" not in str(hidden)
    grant(workspace, restricted, "viewer", "viewer")
    viewer_link = client.get(base_path, headers=auth("viewer")).json()["items"][0]
    assert viewer_link == dict(link, editable=False)
    old_answer = compare("viewer", version=prior)
    assert old_answer["amendments"] == [viewer_link]
    assert all("lot A" not in str(old_answer[field]) for field in ("evidence", "summary"))
    assert compare("viewer")["version_id"] == current["id"]
    assert compare("viewer")["amendments"] == []
    assert compare("viewer", version=prior, question="比较续约条款")["amendments"] == []

    delete_path = f"{base_path}/{link['id']}"
    assert client.delete(delete_path, headers=auth("viewer")).status_code == 404
    grant(workspace, restricted, "editor", "viewer")
    no_match = client.delete(f"{base_path}/{uuid4()}", headers=auth())
    one_editor = client.delete(delete_path, headers=auth())
    assert one_editor.status_code == no_match.status_code == 404 and one_editor.json() == no_match.json()
    grant(workspace, restricted, "editor", "editor")
    assert client.delete(f"{amendment_path}/{link['id']}", headers=auth()).status_code == 204
    assert client.get(base_path, headers=auth()).json() == {"total": 0, "items": []}
    assert client.get(file_url(base, prior), headers=auth()).content == prior_file
    assert client.get(file_url(amendment, supplement), headers=auth()).content == support_file
    actions = ("contract.amendment_link_created", "contract.amendment_link_deleted")
    with workspace.sessions() as session:
        audit = session.execute(select(ContractAudit.action, ContractAudit.contract_id, ContractAudit.version_id).where(
            ContractAudit.action.in_(actions),
        )).all()
    expected = {(action, UUID(contract), UUID(version["id"])) for action in actions
                for contract, version in ((base, prior), (amendment, supplement))}
    assert len(audit) == 4 and set(audit) == expected


def test_invalid_references_and_parallel_duplicate_are_rejected(workspace, documents):
    base, prior, current, _, amendment, supplement, _, _, payload = documents
    path = f"/api/contracts/{base}/amendments"
    foreign = create_record(workspace, "FOREIGN", subject="outsider", library=workspace.foreign_library)
    foreign_version, _ = published(workspace, foreign, "Foreign contract reference material.", subject="outsider")
    foreign_source = chunk_page(workspace, foreign, foreign_version, subject="outsider").json()["items"][0]
    pending = upload(workspace, amendment, make_pdf("Unpublished replacement document"))
    assert chunk_page(workspace, amendment, pending).status_code == 422
    assert chunk_page(workspace, base, supplement).status_code == 404
    cases = [
        (dict(amendment_contract_id=base, amendment_version_id=prior["id"]), 422),
        (dict(amendment_version_id=pending["id"]), 422),
        (dict(amendment_version_id=prior["id"]), 404),
        (dict(base_version_id=current["id"]), 404),
        (dict(amendment_chunk_id=payload["base_chunk_id"]), 404),
        (dict(amendment_contract_id=foreign, amendment_version_id=foreign_version["id"],
              amendment_chunk_id=foreign_source["chunk_id"]), 404),
        (dict(scope_note="  "), 422),
        (dict(topic="misc"), 422),
    ]
    for changes, expected in cases:
        response = workspace.client.post(path, headers=auth(), json=payload | changes)
        assert response.status_code == expected, response.text

    barrier = Barrier(2, timeout=10)

    def create(note):
        barrier.wait()
        return workspace.client.post(path, headers=auth(), json=dict(payload, scope_note=note))

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(create, ("并发请求 A", "并发请求 B")))
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert workspace.client.get(path, headers=auth()).json()["total"] == 1


def test_database_enforces_both_version_and_source_boundaries(workspace, documents):
    base, prior, _, _, amendment, supplement, _, restricted, payload = documents
    with workspace.sessions() as session:
        base_chunk = session.get(ContractChunk, payload["base_chunk_id"])
        amendment_chunk = session.get(ContractChunk, payload["amendment_chunk_id"])
        values = dict(tenant_id=workspace.tenant, base_library_id=workspace.library, base_contract_id=UUID(base),
                      base_version_id=UUID(prior["id"]), base_chunk_ordinal=base_chunk.ordinal,
                      amendment_library_id=restricted, amendment_contract_id=UUID(amendment),
                      amendment_version_id=UUID(supplement["id"]), amendment_chunk_ordinal=amendment_chunk.ordinal,
                      topic="payment", scope_note="直接数据库约束验证")
    foreign = create_record(workspace, "OUTSIDE", subject="outsider", library=workspace.foreign_library)
    foreign_version, _ = published(workspace, foreign, "Outside the current tenant.", subject="outsider")
    violations = [
        dict(base_chunk_ordinal=999),
        dict(amendment_chunk_ordinal=base_chunk.ordinal),
        dict(base_library_id=restricted),
        dict(amendment_library_id=workspace.library),
        dict(amendment_contract_id=UUID(foreign), amendment_version_id=UUID(foreign_version["id"]),
             amendment_library_id=workspace.foreign_library),
        dict(amendment_contract_id=UUID(base), amendment_version_id=UUID(prior["id"]),
             amendment_library_id=workspace.library, amendment_chunk_ordinal=base_chunk.ordinal),
    ]
    for invalid in violations:
        with pytest.raises(IntegrityError), workspace.sessions.begin() as session:
            session.add(ContractAmendment(**(values | invalid)))
    with workspace.sessions.begin() as session:
        session.add(ContractAmendment(**values))


def test_migration_from_contract0003_keeps_original_tables_and_creates_all_link_foreign_keys():
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "backend/app/contracts/migrations"))
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "contract0003")
            original_tables = set(inspect(connection).get_table_names())
            connection.execute(text("INSERT INTO tenants (id, name, status) VALUES (:id, 'Existing', 'active')"),
                               {"id": uuid4().hex})
            command.upgrade(config, "contract0004")
            schema = inspect(connection)
            foreign_keys = {item["name"]: item["referred_table"] for item in schema.get_foreign_keys("contract_amendments")}
            assert set(schema.get_table_names()) == original_tables | {"contract_amendments"}
            assert foreign_keys == {"fk_contract_amendment_base_version": "contract_versions",
                                    "fk_contract_amendment_amendment_version": "contract_versions",
                                    "fk_contract_amendment_base_chunk": "contract_chunks",
                                    "fk_contract_amendment_amendment_chunk": "contract_chunks"}
            command.downgrade(config, "contract0003")
            assert set(inspect(connection).get_table_names()) == original_tables
            assert connection.scalar(text("SELECT name FROM tenants")) == "Existing"
    finally:
        engine.dispose()


def test_analysis_binds_two_references_and_rechecks_supplement_access(workspace, documents):
    base, prior, _, _, amendment, supplement, _, restricted, payload = documents
    client = workspace.client
    assert client.post(f"/api/contracts/{base}/amendments", json=payload, headers=auth()).status_code == 201
    body = {"question": "对比付款条款与补充协议", "contract_ids": [base], "version_id": prior["id"]}
    def analyze(fields):
        return client.post("/api/contracts/analyze", headers=auth("viewer"), json=fields)
    hidden = analyze(body).json()
    assert not hidden["analysis"]["amendments"] and "lot A" not in str(hidden)
    grant(workspace, restricted, "viewer", "viewer")
    data = analyze(body).json()
    result = data["analysis"]
    link, = result["amendments"]
    refs = [result["citations"][i-1] for i in link["citations"]]
    assert [(r["contract_id"], r["version_id"], r["role"]) for r in refs] == [
        (base, prior["id"], "base"), (amendment, supplement["id"], "amendment")]
    followup = {"question": "其中的违约责任和解除条款呢？", "previous_trace_id": data["trace_id"]}
    again = analyze(followup)
    assert again.status_code == 200 and again.json()["rows"][0]["version_id"] == prior["id"]
    with workspace.sessions.begin() as session:
        session.delete(session.scalar(select(KnowledgeBaseUserGrant).where(
            KnowledgeBaseUserGrant.knowledge_base_id == restricted,
            KnowledgeBaseUserGrant.user_id == workspace.viewer)))
    assert analyze(followup).status_code == 404
    assert client.get("/api/contract-query-traces/" + data["trace_id"], headers=auth("viewer")).status_code == 404
