"""Contract library, archive, metadata and detail routes."""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..contracts.access import record_audit, require_contract, require_permission, require_version
from ..contracts.records import matching_contracts
from ..contracts.schemas import (
    ContractCreate,
    ContractEdit,
    ContractListFilters,
)
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    Contract,
    ContractTask,
    ContractVersion,
)
from ..db.models import KnowledgeBase
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService
from . import API_PREFIX
from .responses import contract_response, version_response

router = APIRouter(prefix=API_PREFIX)


@router.get("/contract-libraries")
def libraries(database: Database, identity: Identity):
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    rows = database.scalars(
        select(KnowledgeBase)
        .where(
            KnowledgeBase.id.in_(permissions),
            KnowledgeBase.tenant_id == identity.tenant_id,
        )
        .order_by(KnowledgeBase.name)
    ).all()
    return [{"id": row.id, "name": row.name, "permission": permissions[row.id]} for row in rows]


@router.get("/contracts")
def list_contracts(filters: Annotated[ContractListFilters, Query()], database: Database, identity: Identity):
    matching = matching_contracts(database, identity, filters)
    if filters.number is not None:
        matching = matching.where(Contract.number == filters.number)
    total = database.scalar(select(func.count()).select_from(matching.subquery()))
    page = database.execute(
        matching.order_by(Contract.created_at.desc(), Contract.id).offset(filters.offset).limit(filters.limit)
    ).all()
    return {"items": [contract_response(contract, version) for contract, version in page], "total": total}


@router.post("/contracts", status_code=201)
def create_contract(payload: ContractCreate, database: Database, identity: Identity):
    require_permission(database, identity, payload.library_id, "editor")
    record = Contract(
        id=uuid4(),
        tenant_id=identity.tenant_id,
        knowledge_base_id=payload.library_id,
        number=payload.number,
        title=payload.title,
        kind=payload.kind,
    )
    database.add(record)
    try:
        database.flush()
        record_audit(database, identity, record, "contract.created")
        database.commit()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "合同编号已存在或授权库已变化。") from exc
    return contract_response(record)


@router.get("/contracts/{contract_id}")
def detail(contract_id: UUID, database: Database, identity: Identity):
    record = require_contract(database, identity, contract_id)
    permission = require_permission(database, identity, record.knowledge_base_id)
    versions = (
        select(ContractVersion, ContractTask)
        .outerjoin(
            ContractTask,
            ContractTask.version_id == ContractVersion.id,
        )
        .where(
            ContractVersion.contract_id == record.id,
            ContractVersion.tenant_id == record.tenant_id,
            ContractVersion.knowledge_base_id == record.knowledge_base_id,
        )
    )
    if PERMISSION_LEVELS.get(permission or "", 0) < PERMISSION_LEVELS["editor"]:
        versions = versions.where(ContractVersion.state == "ready")
    rows = database.execute(versions.order_by(ContractVersion.number.desc())).all()
    current = next((version for version, _ in rows if version.id == record.current_version_id), None)
    return {**contract_response(record, current), "versions": [version_response(*entry) for entry in rows]}


@router.patch("/contracts/{contract_id}")
def edit(contract_id: UUID, payload: ContractEdit, database: Database, identity: Identity):
    record = require_contract(database, identity, contract_id, "editor", lock=True)
    record.title, record.kind = payload.title, payload.kind
    record_audit(database, identity, record, "contract.edited")
    current = (
        require_version(database, record, record.current_version_id) if record.current_version_id else None
    )
    database.commit()
    return contract_response(record, current)
