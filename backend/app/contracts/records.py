"""Contract filters and version fields shared by the archive and analysis."""

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select

from ..db.contracts import (
    Contract,
    ContractExtraction,
    ContractVersion,
    select_version_chunks,
)
from ..security.authorization import AuthorizationService
from .structured import EXTRACTION_VERSION, extract_structured


def version_fields(version):
    return {
        "party_a": version.party_a if version else None,
        "party_b": version.party_b if version else None,
        "amount": str(version.amount) if version and version.amount is not None else None,
        "currency": version.currency if version else None,
        "signed_on": version.signed_on if version else None,
        "expires_on": version.expires_on if version else None,
    }


def validate_fields(fields):
    if fields["amount"] is not None and fields["currency"] is None:
        raise HTTPException(422, "请同时填写金额和币种。")
    if fields["signed_on"] and fields["expires_on"] and fields["signed_on"] > fields["expires_on"]:
        raise HTTPException(422, "到期日应在签署日当天或之后。")


def matching_contracts(
    database,
    identity,
    filters,
    *,
    ids=None,
    version_id=None,
    scope=None,
    minimum_inclusive=True,
    maximum_amount=None,
    maximum_inclusive=True,
):
    if (filters.minimum_amount is not None or maximum_amount is not None) and not filters.currency:
        raise HTTPException(422, "按金额筛选时需要指定币种。")
    if filters.expires_from and filters.expires_to and filters.expires_from > filters.expires_to:
        raise HTTPException(422, "到期日筛选起点应早于或等于终点。")
    if scope is None:
        scope = AuthorizationService(database).list_readable_knowledge_base_ids(principal=identity)
    conditions = [Contract.tenant_id == identity.tenant_id, Contract.knowledge_base_id.in_(scope)]
    if filters.kind is not None:
        conditions.append(Contract.kind == filters.kind)
    if filters.library_id is not None:
        conditions.append(Contract.knowledge_base_id == filters.library_id)
    if ids is not None:
        conditions.append(Contract.id.in_(ids))
    if version_id is not None:
        conditions.append(ContractVersion.id == version_id)
    if filters.party:
        normalized = normalize_party(filters.party)
        conditions.append(
            or_(
                *(
                    func.lower(func.replace(column, " ", "")) == normalized
                    for column in (ContractVersion.party_a, ContractVersion.party_b)
                )
            )
        )
    if filters.minimum_amount is not None:
        amount = ContractVersion.amount
        conditions.append(
            amount >= filters.minimum_amount if minimum_inclusive else amount > filters.minimum_amount
        )
    if maximum_amount is not None:
        amount = ContractVersion.amount
        conditions.append(amount <= maximum_amount if maximum_inclusive else amount < maximum_amount)
    for value, predicate in (
        (filters.currency, ContractVersion.currency == filters.currency),
        (
            filters.expires_from,
            ContractVersion.expires_on >= filters.expires_from if filters.expires_from is not None else None,
        ),
        (
            filters.expires_to,
            ContractVersion.expires_on <= filters.expires_to if filters.expires_to is not None else None,
        ),
    ):
        if value is not None:
            conditions.append(predicate)
    return (
        select(Contract, ContractVersion)
        .outerjoin(
            ContractVersion,
            and_(
                ContractVersion.contract_id == Contract.id,
                ContractVersion.tenant_id == Contract.tenant_id,
                ContractVersion.knowledge_base_id == Contract.knowledge_base_id,
                ContractVersion.id == (version_id if version_id is not None else Contract.current_version_id),
            ),
        )
        .where(*conditions)
    )


def normalize_party(party):
    return "".join(party.split()).casefold()


def version_extraction(database, version):
    saved = database.get(ContractExtraction, version.id)
    if saved is not None and saved.data.get("schema_version") == EXTRACTION_VERSION:
        return saved, saved.data
    return saved, extract_structured(database.scalars(select_version_chunks(version)).all())
