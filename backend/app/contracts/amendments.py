from collections import defaultdict
from datetime import UTC
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import StringConstraints
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from ..db.dependencies import get_database_session
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService
from ..security.dependencies import get_current_principal
from ..security.principal import Principal
from .models import (
    Contract,
    ContractAmendment,
    ContractChunk,
    ContractVersion,
    select_version_chunks,
)
from .schemas import RequestModel

router = APIRouter()
Database = Annotated[Session, Depends(get_database_session)]
Identity = Annotated[Principal, Depends(get_current_principal)]
AmendmentTopic = Literal["payment", "renewal", "termination", "breach", "other"]
ChunkId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
PageLimit = Annotated[int, Query(ge=1, le=100)]
PageOffset = Annotated[int, Query(ge=0)]


class AmendmentCreate(RequestModel):
    base_version_id: UUID
    base_chunk_id: ChunkId
    amendment_contract_id: UUID
    amendment_version_id: UUID
    amendment_chunk_id: ChunkId
    topic: AmendmentTopic
    scope_note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _contract_for_link(database, identity, contract_id, required="viewer"):
    from .api import _contract

    try:
        return _contract(database, identity, contract_id, required)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "合同不存在或无权访问。") from exc
        raise


def _ready_version(database, record, version_id):
    from .api import _version

    version = _version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(422, "仅已就绪的合同版本可以引用。")
    return version


def _authorized_links(identity, permissions):
    return (
        ContractAmendment.tenant_id == identity.tenant_id,
        ContractAmendment.base_library_id.in_(permissions),
        ContractAmendment.amendment_library_id.in_(permissions),
    )


def _involves(contract_id):
    return or_(ContractAmendment.base_contract_id == contract_id, ContractAmendment.amendment_contract_id == contract_id)


def _editable(permission):
    return PERMISSION_LEVELS.get(permission, 0) >= PERMISSION_LEVELS["editor"]


def _ready_links():
    base, amendment = aliased(Contract), aliased(Contract)
    base_version, amendment_version = aliased(ContractVersion), aliased(ContractVersion)
    base_chunk, amendment_chunk = aliased(ContractChunk), aliased(ContractChunk)
    return (
        select(ContractAmendment, base, base_version, base_chunk, amendment, amendment_version, amendment_chunk)
        .select_from(ContractAmendment)
        .join(base, tuple_(base.tenant_id, base.knowledge_base_id, base.id) == tuple_(
            ContractAmendment.tenant_id, ContractAmendment.base_library_id, ContractAmendment.base_contract_id))
        .join(amendment, tuple_(amendment.tenant_id, amendment.knowledge_base_id, amendment.id) == tuple_(
            ContractAmendment.tenant_id, ContractAmendment.amendment_library_id, ContractAmendment.amendment_contract_id))
        .join(base_version, tuple_(base_version.tenant_id, base_version.knowledge_base_id,
                                   base_version.contract_id, base_version.id) == tuple_(
            base.tenant_id, base.knowledge_base_id, base.id, ContractAmendment.base_version_id))
        .join(amendment_version, tuple_(amendment_version.tenant_id, amendment_version.knowledge_base_id,
                                        amendment_version.contract_id, amendment_version.id) == tuple_(
            amendment.tenant_id, amendment.knowledge_base_id, amendment.id, ContractAmendment.amendment_version_id))
        .join(base_chunk, tuple_(base_chunk.tenant_id, base_chunk.knowledge_base_id,
                                 base_chunk.version_id, base_chunk.ordinal) == tuple_(
            base_version.tenant_id, base_version.knowledge_base_id, base_version.id, ContractAmendment.base_chunk_ordinal))
        .join(amendment_chunk, tuple_(amendment_chunk.tenant_id, amendment_chunk.knowledge_base_id,
                                      amendment_chunk.version_id, amendment_chunk.ordinal) == tuple_(
            amendment_version.tenant_id, amendment_version.knowledge_base_id, amendment_version.id,
            ContractAmendment.amendment_chunk_ordinal))
        .where(base_version.state == "ready", amendment_version.state == "ready")
    )


def _source(chunk):
    return {
        "chunk_id": chunk.id, "page": chunk.page, "text": chunk.text,
        "source_kind": getattr(chunk, "source_kind", None), "source_anchor": getattr(chunk, "source_anchor", None),
    }


def _reference(record, version, chunk):
    return {"contract_id": record.id, "title": record.title, "number": record.number,
            "version_id": version.id, "version": version.number, **_source(chunk)}


def _payload(row, permissions):
    link, base, base_version, base_chunk, amendment, amendment_version, amendment_chunk = row
    created_at = link.created_at if link.created_at.tzinfo is not None else link.created_at.replace(tzinfo=UTC)
    return {
        "id": link.id, "topic": link.topic, "scope_note": link.scope_note, "created_at": created_at,
        "editable": _editable(permissions.get(base.knowledge_base_id)) and _editable(permissions.get(amendment.knowledge_base_id)),
        "base": _reference(base, base_version, base_chunk),
        "amendment": _reference(amendment, amendment_version, amendment_chunk),
    }


def amendments_for_comparison(database, identity, candidates, topic):
    versions = [(record.id, version.id) for record, version in candidates if version is not None and version.state == "ready"]
    if not versions or topic is None:
        return {}
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    statement = _ready_links().where(
        *_authorized_links(identity, permissions), ContractAmendment.topic == topic,
        tuple_(ContractAmendment.base_contract_id, ContractAmendment.base_version_id).in_(versions),
    ).order_by(ContractAmendment.created_at, ContractAmendment.id)
    result = defaultdict(list)
    for row in database.execute(statement):
        result[row[0].base_contract_id].append(_payload(row, permissions))
    return dict(result)


@router.get("/contracts/{contract_id}/versions/{version_id}/chunks")
def list_version_chunks(contract_id: UUID, version_id: UUID, database: Database, identity: Identity,
                        limit: PageLimit = 50, offset: PageOffset = 0):
    record = _contract_for_link(database, identity, contract_id)
    version = _ready_version(database, record, version_id)
    statement = select_version_chunks(version)
    total = database.scalar(statement.with_only_columns(func.count(), maintain_column_froms=True).order_by(None))
    items = [{"ordinal": chunk.ordinal, **_source(chunk)} for chunk in database.scalars(statement.limit(limit).offset(offset))]
    return {"items": items, "total": total}


@router.get("/contracts/{contract_id}/amendments")
def list_amendments(contract_id: UUID, database: Database, identity: Identity,
                    limit: PageLimit = 50, offset: PageOffset = 0):
    _contract_for_link(database, identity, contract_id)
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    statement = _ready_links().where(*_authorized_links(identity, permissions), _involves(contract_id))
    total = database.scalar(statement.with_only_columns(func.count(), maintain_column_froms=True))
    page = statement.order_by(ContractAmendment.created_at.desc(), ContractAmendment.id).limit(limit).offset(offset)
    return {"items": [_payload(row, permissions) for row in database.execute(page)], "total": total}


@router.post("/contracts/{contract_id}/amendments", status_code=201)
def create_amendment(contract_id: UUID, payload: AmendmentCreate, database: Database, identity: Identity):
    from .api import _audit

    base = _contract_for_link(database, identity, contract_id, "editor")
    amendment = _contract_for_link(database, identity, payload.amendment_contract_id, "editor")
    if base.id == amendment.id:
        raise HTTPException(422, "主合同与补充协议须为不同合同。")
    base_version = _ready_version(database, base, payload.base_version_id)
    amendment_version = _ready_version(database, amendment, payload.amendment_version_id)
    base_chunk = database.scalar(select_version_chunks(base_version).where(ContractChunk.id == payload.base_chunk_id))
    amendment_chunk = database.scalar(select_version_chunks(amendment_version).where(ContractChunk.id == payload.amendment_chunk_id))
    if base_chunk is None or amendment_chunk is None:
        raise HTTPException(404, "引用片段不属于选定版本。")
    link = ContractAmendment(
        tenant_id=identity.tenant_id, base_library_id=base.knowledge_base_id, base_contract_id=base.id,
        base_version_id=base_version.id, base_chunk_ordinal=base_chunk.ordinal,
        amendment_library_id=amendment.knowledge_base_id, amendment_contract_id=amendment.id,
        amendment_version_id=amendment_version.id, amendment_chunk_ordinal=amendment_chunk.ordinal,
        topic=payload.topic, scope_note=payload.scope_note,
    )
    database.add(link)
    try:
        database.flush()
        _audit(database, identity, base, "contract.amendment_link_created", base_version.id)
        _audit(database, identity, amendment, "contract.amendment_link_created", amendment_version.id)
        result = _payload((link, base, base_version, base_chunk, amendment, amendment_version, amendment_chunk),
                          {base.knowledge_base_id: "editor", amendment.knowledge_base_id: "editor"})
        database.commit()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "该补充协议关联已存在或源版本发生变化。") from exc
    return result


@router.delete("/contracts/{contract_id}/amendments/{link_id}", status_code=204)
def delete_amendment(contract_id: UUID, link_id: UUID, database: Database, identity: Identity):
    from .api import _audit

    _contract_for_link(database, identity, contract_id, "editor")
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    editable_libraries = {library for library, permission in permissions.items() if _editable(permission)}
    link = database.scalar(select(ContractAmendment).where(
        *_authorized_links(identity, editable_libraries), _involves(contract_id), ContractAmendment.id == link_id,
    ).with_for_update())
    if link is None:
        raise HTTPException(404, "补充协议关联不存在或无权访问。")
    base = _contract_for_link(database, identity, link.base_contract_id, "editor")
    amendment = _contract_for_link(database, identity, link.amendment_contract_id, "editor")
    _audit(database, identity, base, "contract.amendment_link_deleted", link.base_version_id)
    _audit(database, identity, amendment, "contract.amendment_link_deleted", link.amendment_version_id)
    database.delete(link)
    database.commit()
    return Response(status_code=204)
