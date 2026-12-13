"""Manufacturing review bindings, separate from document UUID evidence."""
import json

from sqlalchemy import select

from ..db.business_models import QARunBusinessScope
from ..manufacturing.answer_context import ManufacturingAnswerContext, business_citation
from ..manufacturing.execution_contracts import context_from_payload
from .reviews import ReviewConflict
from .review_schemas import ExecutionBusinessEvidenceInput, BatchBusinessEvidenceInput


def business_rows(store, run):
    return list(store.session.scalars(select(QARunBusinessScope).where(
        QARunBusinessScope.tenant_id == run.tenant_id, QARunBusinessScope.run_id == run.id)))


def is_manufacturing(store, run):
    return bool(business_rows(store, run)) or run.snapshot_json.get("schema_version") == 3


def observed_context(store, run):
    try:
        data = run.snapshot_json["manufacturing"]
        if run.snapshot_json["schema_version"] != 3 or run.snapshot_status != "captured":
            raise ValueError()
        if data["validation"] != dict(source_verified=True, document_scope_verified=True,
                business_citations_verified=True, mes_reads=3):
            raise ValueError()
        context = context_from_payload(data["business_context"])
        rows = business_rows(store, run)
        if (context.record.tenant_id != run.tenant_id or len(rows) != 1 or
                (rows[0].source_system_id, rows[0].plant_code, rows[0].work_order_id) !=
                (context.record.source_system_id, context.record.plant_code, context.record.work_order_id)):
            raise ValueError()
        return context
    except (KeyError, TypeError, ValueError):
        raise ReviewConflict("制造快照或业务范围不完整，须重新采集后审核。") from None


def evidence_options(store, run):
    context = observed_context(store, run)
    return json.loads(json.dumps([business_citation(item, context)
        for item in ManufacturingAnswerContext(context, None).items], ensure_ascii=False))


def resolve_business_evidence(store, run, selected):
    if not is_manufacturing(store, run):
        if selected:
            raise ReviewConflict("普通样本不能附加工单字段证据。")
        return []
    if not selected:
        return []
    options = {row["citation_id"]: row for row in evidence_options(store, run)}
    if len({row.citation_id for row in selected}) != len(selected):
        raise ReviewConflict("业务字段证据不能重复。")
    result = []
    for chosen in selected:
        expected = options.get(chosen.citation_id)
        batch_source=context_from_payload(run.snapshot_json['manufacturing']['business_context']).record.schema_version=='openmes-work-order-v1'
        model=BatchBusinessEvidenceInput if batch_source else ExecutionBusinessEvidenceInput
        identities=('batch_id','step_id') if batch_source else ('operation_id','job_card_id')
        if (expected is None or expected.get('source_entity') and not isinstance(chosen, model)
                or expected.get('source_entity') and any(getattr(chosen,key,None)!=expected.get(key) for key in identities)
                or any(expected.get(key) != value for key, value in chosen.model_dump().items())):
            raise ReviewConflict("工单字段、值、来源身份、修订或哈希与当次快照不一致。")
        result.append(expected)
    return result
