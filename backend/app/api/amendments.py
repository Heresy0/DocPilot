"""Create and inspect version-pinned supplemental agreements."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..contracts.access import record_audit
from ..contracts.amendments import (
    amendment_payload,
    amendment_source,
    authorized_links,
    can_edit,
    contract_for_link,
    involves,
    ready_links,
    ready_version,
)
from ..contracts.schemas import RequestModel
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    ContractAmendment,
    ContractChunk,
    select_version_chunks,
)
from ..security.authorization import AuthorizationService

router = APIRouter()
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


@router.get("/contracts/{contract_id}/versions/{version_id}/chunks")
def list_version_chunks(
    contract_id: UUID,
    version_id: UUID,
    database: Database,
    identity: Identity,
    limit: PageLimit = 50,
    offset: PageOffset = 0,
):
    record = contract_for_link(database, identity, contract_id)
    version = ready_version(database, record, version_id)
    statement = select_version_chunks(version)
    total = database.scalar(
        statement.with_only_columns(func.count(), maintain_column_froms=True).order_by(None)
    )
    items = [
        {"ordinal": chunk.ordinal, **amendment_source(chunk)}
        for chunk in database.scalars(statement.limit(limit).offset(offset))
    ]
    return {"items": items, "total": total}


@router.get("/contracts/{contract_id}/amendments")
def list_amendments(
    contract_id: UUID, database: Database, identity: Identity, limit: PageLimit = 50, offset: PageOffset = 0
):
    contract_for_link(database, identity, contract_id)
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    statement = ready_links().where(*authorized_links(identity, permissions), involves(contract_id))
    total = database.scalar(statement.with_only_columns(func.count(), maintain_column_froms=True))
    page = (
        statement.order_by(ContractAmendment.created_at.desc(), ContractAmendment.id)
        .limit(limit)
        .offset(offset)
    )
    return {"items": [amendment_payload(row, permissions) for row in database.execute(page)], "total": total}


@router.post("/contracts/{contract_id}/amendments", status_code=201)
def create_amendment(contract_id: UUID, payload: AmendmentCreate, database: Database, identity: Identity):
    base = contract_for_link(database, identity, contract_id, "editor")
    amendment = contract_for_link(database, identity, payload.amendment_contract_id, "editor")
    if base.id == amendment.id:
        raise HTTPException(422, "主合同与补充协议须为不同合同。")
    base_version = ready_version(database, base, payload.base_version_id)
    amendment_version = ready_version(database, amendment, payload.amendment_version_id)
    base_chunk = database.scalar(
        select_version_chunks(base_version).where(ContractChunk.id == payload.base_chunk_id)
    )
    amendment_chunk = database.scalar(
        select_version_chunks(amendment_version).where(ContractChunk.id == payload.amendment_chunk_id)
    )
    if base_chunk is None or amendment_chunk is None:
        raise HTTPException(404, "引用片段不属于选定版本。")
    link = ContractAmendment(
        tenant_id=identity.tenant_id,
        base_library_id=base.knowledge_base_id,
        base_contract_id=base.id,
        base_version_id=base_version.id,
        base_chunk_ordinal=base_chunk.ordinal,
        amendment_library_id=amendment.knowledge_base_id,
        amendment_contract_id=amendment.id,
        amendment_version_id=amendment_version.id,
        amendment_chunk_ordinal=amendment_chunk.ordinal,
        topic=payload.topic,
        scope_note=payload.scope_note,
    )
    database.add(link)
    try:
        database.flush()
        record_audit(database, identity, base, "contract.amendment_link_created", base_version.id)
        record_audit(database, identity, amendment, "contract.amendment_link_created", amendment_version.id)
        result = amendment_payload(
            (link, base, base_version, base_chunk, amendment, amendment_version, amendment_chunk),
            {base.knowledge_base_id: "editor", amendment.knowledge_base_id: "editor"},
        )
        database.commit()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "该补充协议关联已存在或源版本发生变化。") from exc
    return result


@router.delete("/contracts/{contract_id}/amendments/{link_id}", status_code=204)
def delete_amendment(contract_id: UUID, link_id: UUID, database: Database, identity: Identity):
    contract_for_link(database, identity, contract_id, "editor")
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    editable_libraries = {library for library, permission in permissions.items() if can_edit(permission)}
    link = database.scalar(
        select(ContractAmendment)
        .where(
            *authorized_links(identity, editable_libraries),
            involves(contract_id),
            ContractAmendment.id == link_id,
        )
        .with_for_update()
    )
    if link is None:
        raise HTTPException(404, "补充协议关联不存在或无权访问。")
    base = contract_for_link(database, identity, link.base_contract_id, "editor")
    amendment = contract_for_link(database, identity, link.amendment_contract_id, "editor")
    record_audit(database, identity, base, "contract.amendment_link_deleted", link.base_version_id)
    record_audit(database, identity, amendment, "contract.amendment_link_deleted", link.amendment_version_id)
    database.delete(link)
    database.commit()
    return Response(status_code=204)
