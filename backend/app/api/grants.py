"""Explicit grants scoped to a single contract library, without changing any OIDC identities."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from ..contracts.access import require_permission
from ..core.dependencies import Database, Identity
from ..db.contracts import ContractAccessAudit
from ..db.models import (
    Department,
    DepartmentMembership,
    KnowledgeBase,
    KnowledgeBaseDepartmentGrant,
    KnowledgeBaseUserGrant,
    User,
)
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService

router = APIRouter(prefix="/contract-libraries/{library_id}")
Subject = Literal["user", "department"]
Role = Literal["viewer", "editor", "admin"]
Offset = Annotated[int, Query(ge=0, le=2_000_000_000)]
Limit = Annotated[int, Query(ge=1, le=50)]
GROUP = KnowledgeBaseDepartmentGrant
DIRECT = KnowledgeBaseUserGrant


class ChangeGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_kind: Subject
    subject_id: UUID
    previous: Role | None
    permission: Role | None


def _models(kind):
    return (User, DIRECT, "user_id") if kind == "user" else (Department, GROUP, "department_id")


def _admin(database, identity, library_id, *, lock=False):
    require_permission(database, identity, library_id, "admin")
    scope = select(KnowledgeBase).where(KnowledgeBase.id == library_id,
                                        KnowledgeBase.tenant_id == identity.tenant_id,
                                        KnowledgeBase.status == "active")
    library = database.scalar(scope.with_for_update().execution_options(populate_existing=True) if lock else scope)
    if library is None:
        raise HTTPException(404, "合同库不可用。")
    if lock:
        # A concurrent operation may have revoked this actor while we waited for the library lock.
        require_permission(database, identity, library_id, "admin")
    return library


def _inherited(database, library, users):
    membership = DepartmentMembership
    rows = database.execute(select(membership.user_id, Department.name, GROUP.permission).select_from(membership)
                            .join(Department, and_(Department.tenant_id == membership.tenant_id,
                                                   Department.id == membership.department_id))
                            .join(GROUP, and_(GROUP.tenant_id == Department.tenant_id,
                                             GROUP.department_id == Department.id))
                            .where(membership.tenant_id == library.tenant_id, Department.status == "active",
                                   GROUP.knowledge_base_id == library.id, membership.user_id.in_(users))
                            .order_by(Department.name, Department.id))
    grants = {}
    for user_id, name, permission in rows:
        grants.setdefault(user_id, []).append({"name": name, "permission": permission})
    return grants


@router.get("/access")
def list_grants(library_id: UUID, database: Database, identity: Identity, subject_kind: Subject = "user",
                search: Annotated[str, Query(max_length=80)] = "", offset: Offset = 0, limit: Limit = 20):
    library = _admin(database, identity, library_id)
    if "\x00" in search:
        raise HTTPException(422, "名称包含无效字符。")
    target, grant, key = _models(subject_kind)
    lookup = select(target.id, target.name, grant.permission).select_from(target).outerjoin(grant, and_(
        grant.tenant_id == target.tenant_id, grant.knowledge_base_id == library.id, getattr(grant, key) == target.id,
    )).where(target.tenant_id == identity.tenant_id, target.status == "active")
    if search.strip():
        lookup = lookup.where(target.name.icontains(search.strip(), autoescape=True))
    count = database.execute(select(func.count()).select_from(lookup.subquery())).scalar_one()
    rows = database.execute(lookup.order_by(target.name, target.id).offset(offset).limit(limit)).all()
    groups = _inherited(database, library, [row.id for row in rows]) if rows and target is User else {}
    items = []
    for identifier, name, permission in rows:
        inherited = groups.get(identifier, [])
        roles = [item["permission"] for item in inherited]
        if library.visibility == "company" and target is User:
            roles.append("viewer")
        if permission:
            roles.append(permission)
        items.append({"id": identifier, "name": name, "permission": permission, "departments": inherited,
                      "self": target is User and identifier == identity.user_id,
                      "effective": max(roles, key=PERMISSION_LEVELS.__getitem__, default=None)})
    require_permission(database, identity, library_id, "admin")
    return {"items": items, "total": count, "subject_kind": subject_kind, "visibility": library.visibility,
            "next_offset": offset + len(rows) if offset + len(rows) < count else None}


@router.put("/access")
def update_grant(library_id: UUID, payload: ChangeGrant, database: Database, identity: Identity):
    library = _admin(database, identity, library_id, lock=True)
    target, grant, key = _models(payload.subject_kind)
    subject = database.scalar(select(target.id).where(target.tenant_id == library.tenant_id,
                                                       target.id == payload.subject_id,
                                                       target.status == "active").with_for_update())
    if subject is None:
        raise HTTPException(404, "账号或部门不可用。")
    keys = {key: subject}
    row = database.scalar(select(grant).filter_by(tenant_id=library.tenant_id, knowledge_base_id=library.id,
                                                   **keys).with_for_update().execution_options(populate_existing=True))
    previous = row.permission if row else None
    if previous != payload.previous:
        raise HTTPException(409, "授权已变化，请刷新后重新确认。")
    if previous == payload.permission:
        raise HTTPException(422, "授权没有变化。")
    if payload.permission is None:
        database.delete(row)
    elif row:
        row.permission = payload.permission
    else:
        database.add(grant(tenant_id=library.tenant_id, knowledge_base_id=library.id,
                           permission=payload.permission, **keys))
    event = ContractAccessAudit(tenant_id=library.tenant_id, library_id=library.id, actor_id=identity.user_id,
                                previous_permission=previous, new_permission=payload.permission, **keys)
    database.add(event)
    try:
        database.flush()
        current = AuthorizationService(database).get_permission(principal=identity, knowledge_base_id=library.id)
        if current != "admin":
            raise HTTPException(409, "该操作会移除你本人的管理权限。请由其他管理员处理。")
        database.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "授权冲突，请刷新后重新确认。") from exc
    return {"audit_id": event.id, "permission": event.new_permission}


@router.get("/access-audit")
def grant_history(library_id: UUID, database: Database, identity: Identity, offset: Offset = 0, limit: Limit = 20):
    library = _admin(database, identity, library_id)
    log = ContractAccessAudit
    member = aliased(User)
    statement = select(log, User.name, member.name, Department.name).select_from(log).join(
        User, and_(User.tenant_id == log.tenant_id, User.id == log.actor_id)
    ).outerjoin(member, and_(member.tenant_id == log.tenant_id, member.id == log.user_id)
    ).outerjoin(Department, and_(Department.tenant_id == log.tenant_id, Department.id == log.department_id)
    ).where(log.tenant_id == library.tenant_id, log.library_id == library.id)
    total = database.execute(select(func.count()).select_from(statement.subquery())).scalar_one()
    rows = database.execute(statement.order_by(log.created_at.desc(), log.id.desc()).offset(offset).limit(limit)).all()
    items = [{"id": row.id, "created_at": row.created_at, "actor": actor,
              "subject_kind": "user" if row.user_id else "department", "name": user or department,
              "subject_id": row.user_id or row.department_id, "previous": row.previous_permission,
              "permission": row.new_permission} for row, actor, user, department in rows]
    return {"items": items, "total": total, "next_offset": offset + len(rows) if offset + len(rows) < total else None}
