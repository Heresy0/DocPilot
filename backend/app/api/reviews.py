"""Version-specific extraction, reviewed values and clause decisions."""

from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
)
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..contracts.access import record_audit, require_contract, require_permission, require_version
from ..contracts.records import validate_fields, version_extraction, version_fields
from ..contracts.schemas import (
    ContractFields,
    FieldReview,
    Kind,
    Number,
)
from ..contracts.terms import ClauseReview, read_reviews
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    Contract,
    ContractExtraction,
    ContractFieldReview,
)
from . import API_PREFIX

router = APIRouter(prefix=API_PREFIX)


def _structured_response(database, version, extraction):
    latest = (
        select(
            ContractFieldReview.id,
            func.row_number()
            .over(
                partition_by=ContractFieldReview.field,
                order_by=(ContractFieldReview.created_at.desc(), ContractFieldReview.id.desc()),
            )
            .label("position"),
        )
        .where(ContractFieldReview.version_id == version.id, ContractFieldReview.field != "clause")
        .subquery()
    )
    reviews = database.scalars(
        select(ContractFieldReview)
        .join(latest, latest.c.id == ContractFieldReview.id)
        .where(latest.c.position == 1)
    )
    record = database.get(Contract, version.contract_id)
    return {
        **extraction,
        "current_values": {**version_fields(version), "number": record.number, "kind": record.kind},
        "clause_reviews": read_reviews(database, [version.id]).get(version.id, {}),
        "reviews": {
            row.field: {
                "id": row.id,
                "candidate_id": row.candidate["id"],
                "action": row.action,
                "value": row.value,
                "reviewed_at": row.created_at,
                "extraction_version": row.extraction_version,
            }
            for row in reviews
        },
    }


@router.get("/contracts/{contract_id}/versions/{version_id}/structured")
def structured_version(contract_id: UUID, version_id: UUID, database: Database, identity: Identity):
    record = require_contract(database, identity, contract_id)
    version = require_version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    _, extraction = version_extraction(database, version)
    result = _structured_response(database, version, extraction)
    require_permission(database, identity, record.knowledge_base_id)
    return result


@router.post("/contracts/{contract_id}/versions/{version_id}/structured/reviews")
def review_structured_field(
    contract_id: UUID, version_id: UUID, payload: FieldReview, database: Database, identity: Identity
):
    record = require_contract(database, identity, contract_id, "editor")
    version = require_version(database, record, version_id, lock=True)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    saved, extraction = version_extraction(database, version)
    candidates = extraction["fields"].get(payload.field, ())
    candidate = next((entry for entry in candidates if entry["id"] == payload.candidate_id), None)
    if candidate is None:
        hint = next(
            (item for item in extraction.get("review_hints", ()) if item["id"] == payload.candidate_id), None
        )
        allowed = {"party": {"party_a", "party_b"}, "currency": {"currency"}}
        if hint is None or payload.field not in allowed[hint["kind"]]:
            raise HTTPException(404, "选定字段的原文候选不存在。")
        if payload.action != "correct" or not payload.value:
            raise HTTPException(422, "线索没有确定的字段值，需要人工指定。")
        if hint["kind"] == "party":
            opposite = "party_b" if payload.field == "party_a" else "party_a"
            if payload.value != hint["value"] or getattr(version, opposite) == hint["value"]:
                raise HTTPException(422, "请核对主体名称和对应角色。")
        candidate = hint
    if (payload.action == "correct") != (payload.value is not None):
        raise HTTPException(422, "修正字段需提交修正值，确认与驳回使用已有候选。")

    target = version
    if payload.field in ("number", "kind"):
        record = require_contract(database, identity, contract_id, "editor", lock=True)
        if record.current_version_id != version.id:
            raise HTTPException(409, "历史版本不能更新现行档案编号或类型。")
        target = record
    before = getattr(target, payload.field)
    value = None
    if payload.action != "reject":
        try:
            raw = payload.value if payload.action == "correct" else candidate["value"]
            if target is record:
                value = TypeAdapter(Kind if payload.field == "kind" else Number).validate_python(raw)
            else:
                value = getattr(ContractFields.model_validate({payload.field: raw}), payload.field)
        except ValidationError as exc:
            raise HTTPException(422, "复核后的字段值格式有误。") from exc
        fields = {name: getattr(version, name) for name in ContractFields.model_fields}
        validate_fields({**fields, payload.field: value})
    require_permission(database, identity, record.knowledge_base_id, "editor")
    if saved is None:
        database.add(ContractExtraction(version_id=version.id, data=extraction))
    if payload.action != "reject":
        setattr(target, payload.field, value)
    database.add(
        ContractFieldReview(
            version_id=version.id,
            reviewer_id=identity.user_id,
            field=payload.field,
            action=payload.action,
            candidate=candidate,
            extraction_version=extraction["schema_version"],
            previous_value=str(before) if before is not None else None,
            value=str(value) if value is not None else None,
        )
    )
    record_audit(database, identity, record, "contract.field_candidate_reviewed", version.id)
    try:
        database.flush()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "档案字段冲突，请检查编号。") from exc
    result = _structured_response(database, version, extraction)
    database.commit()
    return result


@router.post("/contracts/{contract_id}/versions/{version_id}/structured/clauses")
def review_term(
    contract_id: UUID, version_id: UUID, payload: ClauseReview, database: Database, identity: Identity
):
    record = require_contract(database, identity, contract_id, "editor")
    version = require_version(database, record, version_id, lock=True)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    _, extraction = version_extraction(database, version)
    clause = next((item for item in extraction["clauses"] if item["id"] == payload.candidate_id), None)
    if not clause:
        raise HTTPException(404, "该版本中未找到此条款。")
    prior = read_reviews(database, [version.id]).get(version.id, {}).get(payload.candidate_id)
    if (prior["id"] if prior else None) != payload.previous_review:
        raise HTTPException(409, "复核结论已经变化，请刷新后核对。")
    try:
        reviewed = payload.reviewed(clause)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    require_permission(database, identity, record.knowledge_base_id, "editor")
    database.add(
        ContractFieldReview(
            version_id=version.id,
            reviewer_id=identity.user_id,
            field="clause",
            action=payload.action,
            candidate={**clause, "reviewed": reviewed},
            extraction_version=extraction["schema_version"],
            previous_value=str(prior["id"]) if prior else None,
            value=payload.candidate_id,
        )
    )
    record_audit(database, identity, record, "contract.term_reviewed", version.id)
    database.flush()
    result = _structured_response(database, version, extraction)
    database.commit()
    return result
