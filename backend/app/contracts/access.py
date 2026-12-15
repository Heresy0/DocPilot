"""Tenant-scoped access, row locking and audit records."""

from fastapi import HTTPException
from sqlalchemy import select

from ..db.contracts import (
    Contract,
    ContractAudit,
    ContractVersion,
)
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService


def require_permission(database, identity, library_id, required="viewer"):
    permission = AuthorizationService(database).get_permission(
        principal=identity,
        knowledge_base_id=library_id,
    )
    if PERMISSION_LEVELS.get(permission or "", 0) < PERMISSION_LEVELS[required]:
        raise HTTPException(404, "该资源不存在或无权访问。")
    return permission


def require_contract(database, identity, contract_id, required="viewer", *, lock=False):
    statement = select(Contract).where(Contract.id == contract_id, Contract.tenant_id == identity.tenant_id)
    record = database.scalar(
        statement.with_for_update().execution_options(populate_existing=True) if lock else statement
    )
    if record is None:
        raise HTTPException(404, "合同不存在或无权访问。")
    require_permission(database, identity, record.knowledge_base_id, required)
    return record


def require_version(database, record, version_id, *, lock=False):
    statement = select(ContractVersion).where(
        ContractVersion.contract_id == record.id,
        ContractVersion.id == version_id,
        ContractVersion.tenant_id == record.tenant_id,
        ContractVersion.knowledge_base_id == record.knowledge_base_id,
    )
    result = database.scalar(
        statement.with_for_update().execution_options(populate_existing=True) if lock else statement
    )
    if result is None:
        raise HTTPException(404, "版本不存在。")
    return result


def record_audit(database, identity, record, action, version_id=None):
    database.add(
        ContractAudit(
            tenant_id=identity.tenant_id,
            actor_id=identity.user_id,
            contract_id=record.id,
            version_id=version_id,
            action=action,
        )
    )
