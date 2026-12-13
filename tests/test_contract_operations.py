from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.contracts.models import ContractAccessAudit, ContractQueryTrace
from backend.app.db.models import (Department, DepartmentMembership, KnowledgeBase,
                                   KnowledgeBaseUserGrant, User)
from test_contract_api import auth, create_record, make_pdf, run_job, upload, workspace


def admin(workspace):
    with workspace.sessions.begin() as session:
        actor = session.scalar(select(User.id).where(User.external_subject == "editor"))
        session.get(KnowledgeBaseUserGrant, (workspace.tenant, workspace.library, actor)).permission = "admin"
        dep = Department(tenant_id=workspace.tenant, name="法务")
        session.add(dep)
        session.flush()
        session.add(DepartmentMembership(tenant_id=workspace.tenant, department_id=dep.id, user_id=workspace.viewer))
        return actor, dep.id


def test_grants_are_explicit_tenant_bound_and_atomic(workspace):
    client = workspace.client
    url = f"/api/contract-libraries/{workspace.library}/access"
    body = {"subject_kind": "user", "subject_id": str(workspace.viewer), "previous": "viewer", "permission": None}
    for subject in ("editor", "viewer", "outsider"):
        assert client.get(url, headers=auth(subject)).status_code == 404
        assert client.put(url, headers=auth(subject), json=body).status_code == 404
        assert client.get(url + "-audit", headers=auth(subject)).status_code == 404
    actor, dep = admin(workspace)
    with workspace.sessions.begin() as session:
        foreign = session.scalar(select(User.id).where(User.external_subject == "outsider"))
        disabled = User(tenant_id=workspace.tenant, name="已停用", external_subject="disabled", status="disabled")
        session.add(disabled)
    data = client.get(url, headers=auth()).json()
    assert data["total"] == 2 and data["visibility"] == "restricted"
    assert "external_subject" not in str(data) and "已停用" not in str(data)
    assert client.get(url + "?search=查阅", headers=auth()).json()["items"][0]["id"] == str(workspace.viewer)
    change = lambda **changes: client.put(url, headers=auth(), json={**body, **changes})
    assert change(subject_id=str(foreign)).status_code == 404
    assert change(subject_id=str(disabled.id)).status_code == 404
    assert change(subject_id=str(uuid4())).status_code == 404
    assert change(permission="owner").status_code == 422
    assert change(previous="admin", subject_id=str(actor)).status_code == 409
    assert change(previous=None, permission="admin").status_code == 409
    assert change(permission="viewer").status_code == 422
    assert change(tenant_id=str(workspace.tenant)).status_code == 422
    assert client.get(url + "-audit", headers=auth()).json()["total"] == 0
    assert change(subject_kind="department", subject_id=str(dep), previous=None, permission="editor").status_code == 200
    assert change().status_code == 200
    assert change().status_code == 409
    person = client.get(url + "?search=查阅", headers=auth()).json()["items"][0]
    assert person["effective"] == "editor" and person["permission"] is None
    assert person["departments"] == [{"name": "法务", "permission": "editor"}]
    assert client.get("/api/contract-libraries", headers=auth("viewer")).json()[0]["permission"] == "editor"
    group = client.get(url + "?subject_kind=department", headers=auth()).json()["items"][0]
    assert group["id"] == str(dep) and group["permission"] == "editor"
    assert change(subject_kind="department", subject_id=str(dep), previous="editor").status_code == 200
    assert client.get("/api/contract-libraries", headers=auth("viewer")).json() == []
    events = client.get(url + "-audit?limit=2", headers=auth()).json()
    assert events["total"] == 3 and events["next_offset"] == 2
    assert events["items"][0]["previous"] == "editor" and events["items"][1]["name"] == "合同查阅者"
    assert all(row["actor"] == "合同编辑者" for row in events["items"])
    with workspace.sessions.begin() as session:
        session.get(KnowledgeBase, workspace.library).visibility = "company"
    assert client.get(url + "?search=查阅", headers=auth()).json()["items"][0]["effective"] == "viewer"
    assert client.get("/api/contract-libraries", headers=auth("viewer")).json()[0]["permission"] == "viewer"
    with pytest.raises(IntegrityError), workspace.sessions.begin() as session:
        session.add(ContractAccessAudit(tenant_id=workspace.tenant, library_id=workspace.library,
                                         actor_id=actor, user_id=foreign, new_permission="admin"))


def test_access_guard_when_admin_permission_is_inherited(workspace):
    client = workspace.client
    _, dep = admin(workspace)
    path = f"/api/contract-libraries/{workspace.library}/access"
    payload = {"subject_kind": "department", "subject_id": str(dep), "previous": None, "permission": "admin"}
    assert client.put(path, headers=auth(), json=payload).status_code == 200
    downgrade = {**payload, "previous": "admin", "permission": "editor"}
    assert client.put(path, headers=auth("viewer"), json=downgrade).status_code == 409
    assert client.get(path + "-audit", headers=auth("viewer")).json()["total"] == 1
    assert client.put(path, headers=auth(), json=downgrade).status_code == 200
    assert client.get(path, headers=auth("viewer")).status_code == 404


def test_tasks_or_document_audits_never_expose_foreign_or_unpublished_versions(workspace):
    record = create_record(workspace, "OP-1")
    client = workspace.client
    jobs, audit = "/api/contract-tasks", "/api/contract-audit"
    first = upload(workspace, record, make_pdf("Delivery within 7 days."))
    assert client.get(jobs, headers=auth("viewer")).json()["total"] == 0
    queued = client.get(jobs + "?status=queued", headers=auth()).json()
    assert queued["items"][0]["runs"] == [] and queued["items"][0]["id"] == first["task"]["id"]
    assert run_job(workspace, first) == "succeeded"
    upload(workspace, record, make_pdf("Updated terms."))
    ready = client.get(jobs, headers=auth("viewer")).json()
    assert ready["total"] == 1 and ready["items"][0]["status"] == "succeeded"
    assert [x["stage"] for x in ready["items"][0]["runs"]] == ["parse", "index"]
    assert client.get(jobs + "?limit=1", headers=auth()).json()["next_offset"] == 1
    assert client.get(jobs + "?offset=1", headers=auth()).json()["items"][0]["version"] == 1
    assert client.get(jobs + "?status=unexpected", headers=auth()).status_code == 422
    assert client.get(jobs + "?library_id=" + str(workspace.foreign_library), headers=auth()).status_code == 404
    assert client.get(jobs, headers=auth("outsider")).json()["total"] == 0
    assert client.get(audit, headers=auth("viewer")).status_code == 404
    assert client.get(audit, headers=auth("outsider")).json()["total"] == 0
    events = client.get(audit + "?contract_id=" + record + "&limit=1", headers=auth()).json()
    assert events["total"] >= 3 and events["next_offset"] == 1
    assert events["items"][0]["actor"] == "合同编辑者" and events["items"][0]["version"] == 2


def test_private_history_respects_revoked_library_beyond_page(workspace):
    client = workspace.client
    user = auth("viewer")
    record = create_record(workspace, "OP-2")
    assert run_job(workspace, upload(workspace, record, make_pdf("Shipping costs."))) == "succeeded"
    with workspace.sessions.begin() as session:
        library = KnowledgeBase(tenant_id=workspace.tenant, name="额外合同库", visibility="restricted")
        session.add(library)
        session.flush()
        session.add(KnowledgeBaseUserGrant(tenant_id=workspace.tenant, knowledge_base_id=library.id,
                                            user_id=workspace.viewer, permission="viewer"))
    url = "/api/contract-query-traces"

    def search(offset):
        response = client.post("/api/contracts/full-text", headers=user, json={"question": "Shipping", "offset": offset})
        assert response.status_code == 200
        return response.json()["trace_id"]

    first, second = search(0), search(20)
    review = client.get(url + "/" + first + "/review", headers=user).json()
    assert review["documents"][0]["id"] == record and "Shipping costs" in review["evidence"][0]["text"]
    assert client.get(url + "/" + first + "/review", headers=auth()).status_code == 404
    page = client.get(url + "?limit=1", headers=user).json()
    assert page["next_before"] == second and page["items"][0]["id"] == second and "Shipping" not in str(page)
    assert client.get(url + "?before=" + second, headers=user).json()["items"][0]["id"] == first
    assert client.get(url + "?before=" + second, headers=auth()).status_code == 404
    assert client.get(url, headers=auth()).json()["items"] == []
    with workspace.sessions.begin() as session:
        session.delete(session.get(KnowledgeBaseUserGrant, (workspace.tenant, library.id, workspace.viewer)))
    assert client.get(url + "/" + second, headers=user).status_code == 404
    assert client.get(url + "?before=" + second, headers=user).status_code == 404
    assert [row["id"] for row in client.get(url, headers=user).json()["items"]] == [first]
    with workspace.sessions.begin() as session:
        row = session.get(ContractQueryTrace, UUID(first))
        row.result_count = 21  # Historical trace written before complete scope snapshots.
    assert client.get(url + "/" + first, headers=user).status_code == 404
    assert client.get(url, headers=user).json()["items"] == []


def test_inconclusive_units_and_roles_are_review_hints_not_facts(workspace, tmp_path):
    from scripts.contract_demo import pdf
    path = tmp_path / "header.pdf"
    pdf(path, [["买方：春南信息", "卖方：江林咨询", "合同价款：15万元"]])
    record = create_record(workspace, "OP-3")
    version = upload(workspace, record, path.read_bytes())
    assert run_job(workspace, version) == "succeeded"
    url = f"/api/contracts/{record}/versions/{version['id']}/structured"
    client = workspace.client
    data = client.get(url, headers=auth("viewer")).json()
    assert set(data["fields"]) == {"amount"}
    assert data["current_values"]["party_a"] is None and data["current_values"]["currency"] is None
    buyer, seller, unit = data["review_hints"]
    assert buyer["value"] == "春南信息" and buyer["source"]["page"] == 1 and unit["value"] is None

    def change(hint, field, value, role="editor"):
        return client.post(url + "/reviews", headers=auth(role), json={"field": field, "candidate_id": hint["id"],
                          "action": "correct" if value else "confirm", "value": value})

    assert change(unit, "currency", None).status_code == 422
    assert change(unit, "party_a", "CNY").status_code == 404
    assert change(buyer, "party_b", "其他名称").status_code == 422
    assert change(buyer, "party_b", buyer["value"], "viewer").status_code == 404
    assert change(buyer, "party_b", buyer["value"]).status_code == 200
    assert change(buyer, "party_a", buyer["value"]).status_code == 422
    assert change(seller, "party_a", seller["value"]).status_code == 200
    reviewed = change(unit, "currency", "CNY").json()["current_values"]
    assert reviewed["currency"] == "CNY" and reviewed["party_a"] == "江林咨询" and reviewed["party_b"] == "春南信息"
    assert reviewed["amount"] is None
