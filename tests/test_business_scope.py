from uuid import uuid4
import json

import pytest
from sqlalchemy import create_engine, delete, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.audit_service import AuditService
from backend.app.db.models import (Tenant, User, KnowledgeBase, KnowledgeBaseUserGrant, AuditEvent,
                                   Department, DepartmentMembership, KnowledgeBaseDepartmentGrant)
from backend.app.db.business_models import BusinessScopeGrant, ConversationBusinessBinding, QARunBusinessScope
from backend.app.db.conversation_models import Conversation
from backend.app.db.quality_models import QARun, QARunScope
from backend.app.security.business_grants import BusinessGrantConfig, apply_grants, preview_grants
from backend.app.security.authorization import AuthorizationService
from backend.app.knowledge.conversation.store import ConversationNotFound, ConversationStore
from backend.app.quality.service import FeedbackStore
from backend.app.quality.reviews import ReviewConflict, ReviewStore
from backend.app.security.retrieval_scope import RetrievalScope
from backend.app.security.principal import Principal
from scripts import provision_business_access


@pytest.fixture
def data():
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    for model in (Tenant, User, Department, DepartmentMembership, KnowledgeBase,
                  KnowledgeBaseUserGrant, KnowledgeBaseDepartmentGrant, Conversation, QARun,
                  QARunScope, BusinessScopeGrant, ConversationBusinessBinding, QARunBusinessScope, AuditEvent):
        model.__table__.create(engine)
    tenant, other, user_id, foreign_id, kb = [uuid4() for _ in range(5)]
    with Session(engine) as session:
        session.add_all([Tenant(id=tenant, name="M1 test"), Tenant(id=other, name="M1 other")]); session.flush()
        session.add_all([User(id=user_id, tenant_id=tenant, external_subject="m1-owner", name="owner"),
            User(id=foreign_id, tenant_id=other, external_subject="m1-foreign", name="foreign"),
            KnowledgeBase(id=kb, tenant_id=tenant, name="M1 private", visibility="restricted")]); session.flush()
        session.add(KnowledgeBaseUserGrant(tenant_id=tenant, user_id=user_id, knowledge_base_id=kb, permission="admin"))
        session.commit()
        yield session, Principal(user_id, tenant, "m1-owner"), other, foreign_id, kb
    engine.dispose()


def grant(session, principal, permission="view", plant="HC-P01"):
    session.add(BusinessScopeGrant(tenant_id=principal.tenant_id, user_id=principal.user_id,
        source_system_id="mock-mes-hc", plant_code=plant, permission=permission))
    session.commit()


def config(principal, permissions=("view", "review")):
    return BusinessGrantConfig.model_validate(dict(schema_version="business-grants-v1",
        tenant_id=str(principal.tenant_id), source_system_id="mock-mes-hc", grants=[dict(
            user_id=str(principal.user_id), external_subject=principal.external_subject,
            plant_code="HC-P01", permissions=list(permissions))]))


def history(data, *, bindings=(("mock-mes-hc", "HC-P01"),), snapshot=None, response=None):
    session, principal, _, _, kb = data
    run = QARun(id=uuid4(), tenant_id=principal.tenant_id, user_id=principal.user_id,
                request_id=uuid4().hex, question="private", retrieval_question="private",
                response_json=response or {}, snapshot_json={"schema_version": 3} if snapshot is None else snapshot,
                snapshot_status="captured", config_json={})
    session.add(run)
    session.flush()
    session.add(QARunScope(tenant_id=run.tenant_id, run_id=run.id, knowledge_base_id=kb))
    for source, plant in bindings:
        session.add(QARunBusinessScope(tenant_id=run.tenant_id, run_id=run.id,
                    source_system_id=source, plant_code=plant, work_order_id="WO-017"))
    session.commit()
    return run


def visible(data, run, *, review=False, allowed=None):
    session, principal, _, _, kb = data
    predicates = FeedbackStore(session, principal).scope_predicates({kb} if allowed is None else allowed, review=review)
    return session.scalar(select(QARun.id).where(QARun.id == run.id, *predicates)) is not None


def test_knowledge_admin_has_no_implicit_business_access(data):
    session, principal, _, _, kb = data
    assert AuthorizationService(session).get_permission(principal=principal, knowledge_base_id=kb) == "admin"
    assert not visible(data, history(data))
    ordinary = history(data, bindings=(), snapshot={"schema_version": 2}, response={"business_citations": []})
    assert visible(data, ordinary, review=True)
    assert not visible(data, ordinary, allowed=set())


def test_view_and_review_are_explicit_and_source_scoped(data):
    session, principal, other, foreign_user, kb = data
    run = history(data)
    grant(session, principal, "review")
    assert not visible(data, run)
    assert not visible(data, run, review=True)
    grant(session, principal)
    assert visible(data, run) and visible(data, run, review=True)
    assert not visible(data, run, allowed=set())
    assert not visible((session, Principal(foreign_user, other, "m1-foreign"), None, None, kb), run)
    for binding in (("other-source", "HC-P01"), ("mock-mes-hc", "HC-P02")):
        assert not visible(data, history(data, bindings=(binding,)))
    combined = history(data, bindings=(("mock-mes-hc", "HC-P01"), ("mock-mes-hc", "HC-P02")))
    assert not visible(data, combined)
    grant(session, principal, plant="HC-P02")
    assert visible(data, combined)
    assert not visible(data, combined, review=True)


def test_reviewing_other_users_history_requires_both_grants(data):
    session, owner, _, _, kb = data
    run = history(data)
    other = Principal(uuid4(), owner.tenant_id, "other-reader")
    session.add(User(id=other.user_id, tenant_id=owner.tenant_id, external_subject=other.external_subject, name="other"))
    session.commit()
    viewer = (session, other, None, None, kb)
    grant(session, other)
    assert not visible(viewer, run)
    grant(session, other, "review")
    assert visible(viewer, run)


@pytest.mark.parametrize("snapshot,response", [
    ({"schema_version": 3}, {}), ({"manufacturing": {"context": "private"}}, {}),
    ({"schema_version": 1}, {"work_order_context": {"id": "WO-2"}}),
    ({"schema_version": 1}, {"business_citations": [{"citation_id": "业务1"}]}),
])
def test_incomplete_business_history_is_not_reclassified_as_an_ordinary_run(data, snapshot, response):
    session, principal, *_ = data
    grant(session, principal)
    grant(session, principal, "review")
    run = history(data, bindings=(), snapshot=snapshot, response=response)
    assert not visible(data, run) and not visible(data, run, review=True)


def test_bound_runs_remain_read_only_and_unavailable_for_regression(data):
    session, principal, *_ = data
    grant(session, principal)
    grant(session, principal, "review")
    run = history(data)
    assert visible(data, run, review=True)
    with pytest.raises(ReviewConflict, match="仅供查阅"):
        ReviewStore(session, principal).require_editable(run)


@pytest.mark.parametrize("change", ["subject", "user", "tenant"])
def test_inactive_or_rebound_principal_is_denied(data, change):
    session, principal, *_ = data
    grant(session, principal)
    run = history(data)
    assert visible(data, run)
    if change == "subject": session.get(User, principal.user_id).external_subject = "rebound"
    elif change == "user": session.get(User, principal.user_id).status = "disabled"
    else: session.get(Tenant, principal.tenant_id).status = "disabled"
    session.commit()
    assert not visible(data, run)


def test_bound_conversation_never_reappears_in_ordinary_chat(data):
    session, principal, _, _, kb = data
    store = ConversationStore(session, principal, RetrievalScope(principal.tenant_id, kb))
    private, public = store.create(), store.create()
    session.add(ConversationBusinessBinding(tenant_id=principal.tenant_id, conversation_id=private.id,
        source_system_id="mock-mes-hc", plant_code="HC-P01", work_order_id="WO-017",
        source_revision="r1", payload_sha256="0"*64))
    session.commit()
    for authorized in (False, True):
        if authorized:
            grant(session, principal)
        assert [item.id for item in store.list()] == [public.id]
        with pytest.raises(ConversationNotFound):
            store.get(private.id)
    with pytest.raises(TypeError):
        ConversationStore(session, principal, store.scope, manufacturing=True)
    with pytest.raises(TypeError):
        RetrievalScope(principal.tenant_id, kb, manufacturing=True)


def test_revocation_does_not_delete_historical_access_restrictions(data):
    session, principal, *_ = data
    grant(session, principal)
    run = history(data)
    assert visible(data, run)
    session.execute(delete(BusinessScopeGrant))
    session.commit()
    assert not visible(data, run)
    assert session.scalar(select(func.count()).select_from(QARunBusinessScope)) == 1


@pytest.mark.parametrize("change", ["tenant", "permission", "blank", "duplicate"])
def test_grant_database_constraints(data, change):
    session, principal, other, foreign_user, _ = data
    values = dict(tenant_id=principal.tenant_id, user_id=principal.user_id,
        source_system_id="mock-mes-hc", plant_code="HC-P01", permission="view")
    if change == "tenant": values["user_id"] = foreign_user
    elif change == "permission": values["permission"] = "admin"
    elif change == "blank": values["plant_code"] = " "
    else: grant(session, principal)
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(BusinessScopeGrant(**values)); session.flush()


def test_provision_is_idempotent_audited_and_view_revocation_removes_review(data):
    session, principal, *_ = data
    inputs = config(principal)
    with session.begin(): assert apply_grants(session, inputs)["changed"] == 2
    with session.begin(): assert apply_grants(session, inputs)["changed"] == 0
    with session.begin(): assert apply_grants(session, config(principal, ("view",)), operation="revoke")["changed"] == 2
    assert session.scalar(select(func.count()).select_from(BusinessScopeGrant)) == 0
    assert session.scalar(select(func.count()).select_from(AuditEvent)) == 3


def test_provision_preflights_every_subject_without_creating_or_rebinding_users(data):
    session, principal, *_ = data
    raw = config(principal).model_dump(mode="json")
    raw["grants"].append(dict(user_id=str(uuid4()), external_subject="unknown", plant_code="HC-P01", permissions=["view"]))
    with pytest.raises(ValueError, match="sub"), session.begin():
        apply_grants(session, BusinessGrantConfig.model_validate(raw))
    assert session.scalar(select(func.count()).select_from(BusinessScopeGrant)) == 0
    assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_audit_failure_rolls_back_permission_changes(data, monkeypatch):
    session, principal, *_ = data
    def failed(*args, **kwargs): raise RuntimeError("audit unavailable")
    monkeypatch.setattr(AuditService, "add", failed)
    with pytest.raises(RuntimeError), session.begin(): apply_grants(session, config(principal))
    assert session.scalar(select(func.count()).select_from(BusinessScopeGrant)) == 0


def test_cli_preview_never_connects_to_a_database(data, tmp_path, monkeypatch, capsys):
    _, principal, *_ = data
    path = tmp_path / "grants.json"; path.write_text(config(principal).model_dump_json(), encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    def unexpected_connect(*args, **kwargs): pytest.fail("preview accessed a database")
    monkeypatch.setattr("backend.app.db.session.create_database_engine", unexpected_connect)
    result = provision_business_access.main(["--config", str(path)])
    assert result["apply"] is False and result["database_accessed"] is False
    assert json.loads(capsys.readouterr().out)["requested_permissions"] == 2


def test_review_config_requires_an_explicit_view_permission(data):
    _, principal, *_ = data
    with pytest.raises(ValueError): preview_grants(config(principal, ("review",)))


def test_review_can_be_revoked_without_removing_view(data):
    session, principal, *_ = data
    with session.begin(): apply_grants(session, config(principal))
    with session.begin():
        result = apply_grants(session, config(principal, ("review",)), operation="revoke")
    assert result["changed"] == 1
    run = history(data)
    assert visible(data, run)
    assert not visible(data, run, review=True)
