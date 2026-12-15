"""Look up published links with permissions for both contracts."""

from collections import defaultdict
from datetime import UTC

from fastapi import HTTPException
from sqlalchemy import or_, select, tuple_
from sqlalchemy.orm import aliased

from ..db.contracts import (
    Contract,
    ContractAmendment,
    ContractChunk,
    ContractVersion,
)
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService
from .access import require_contract, require_version


def contract_for_link(database, identity, contract_id, required="viewer"):
    try:
        return require_contract(database, identity, contract_id, required)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "合同不存在或无权访问。") from exc
        raise


def ready_version(database, record, version_id):
    version = require_version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(422, "仅已就绪的合同版本可以引用。")
    return version


def authorized_links(identity, permissions):
    return (
        ContractAmendment.tenant_id == identity.tenant_id,
        ContractAmendment.base_library_id.in_(permissions),
        ContractAmendment.amendment_library_id.in_(permissions),
    )


def involves(contract_id):
    return or_(ContractAmendment.base_contract_id == contract_id, ContractAmendment.amendment_contract_id == contract_id)


def can_edit(permission):
    return PERMISSION_LEVELS.get(permission, 0) >= PERMISSION_LEVELS["editor"]


def ready_links():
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


def amendment_source(chunk):
    return {
        "chunk_id": chunk.id, "page": chunk.page, "text": chunk.text,
        "source_kind": getattr(chunk, "source_kind", None), "source_anchor": getattr(chunk, "source_anchor", None),
    }


def _reference(record, version, chunk):
    return {"contract_id": record.id, "title": record.title, "number": record.number,
            "version_id": version.id, "version": version.number, **amendment_source(chunk)}


def amendment_payload(row, permissions):
    link, base, base_version, base_chunk, amendment, amendment_version, amendment_chunk = row
    created_at = link.created_at if link.created_at.tzinfo is not None else link.created_at.replace(tzinfo=UTC)
    return {
        "id": link.id, "topic": link.topic, "scope_note": link.scope_note, "created_at": created_at,
        "editable": can_edit(permissions.get(base.knowledge_base_id)) and can_edit(permissions.get(amendment.knowledge_base_id)),
        "base": _reference(base, base_version, base_chunk),
        "amendment": _reference(amendment, amendment_version, amendment_chunk),
    }


def amendments_for_comparison(database, identity, candidates, topic):
    versions = [(record.id, version.id) for record, version in candidates if version is not None and version.state == "ready"]
    if not versions or topic is None:
        return {}
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    statement = ready_links().where(
        *authorized_links(identity, permissions), ContractAmendment.topic == topic,
        tuple_(ContractAmendment.base_contract_id, ContractAmendment.base_version_id).in_(versions),
    ).order_by(ContractAmendment.created_at, ContractAmendment.id)
    result = defaultdict(list)
    for row in database.execute(statement):
        result[row[0].base_contract_id].append(amendment_payload(row, permissions))
    return dict(result)
