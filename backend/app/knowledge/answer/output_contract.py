"""Shared output preparation and checks for generation and bounded repair."""
from typing import Literal

from pydantic import BaseModel, Field, create_model

from .contract import direct_answer_errors
from .models import AnswerClaim, EvidenceFirstAnswerDraft
from .validation import interaction_errors


def reference_schema(context, *, claim=False):
    """Use the same current-reference contract for generation and bounded repair."""
    refs = tuple(dict.fromkeys(item.citation_id for item in context.items))
    model = create_model("BoundAnswerClaim", __base__=AnswerClaim,
        citations=(list[Literal[refs]], Field(default_factory=list,
            description='支持本条结论的当前授权来源编号；直接选择，不附加前后缀。')))
    return model if claim else create_model("BoundEvidenceFirstAnswerDraft", __base__=EvidenceFirstAnswerDraft,
        claims=(list[model], Field(default_factory=list)))


def live_generation_schema(context):
    if context is not None and context.items:
        return reference_schema(context)
    return EvidenceFirstAnswerDraft


def prepare_draft(result, *, schema=EvidenceFirstAnswerDraft):
    # 进入内部草稿前按当前约定重新校验，传输层的枚举和子类不提供可信依据。
    result = schema.model_validate(result.model_dump() if isinstance(result, BaseModel) else result)
    # 清理未使用的诊断引文和冗余补查请求，避免将有效的澄清误判为拒答。
    # 其余结论仍须接受校验。
    if any(row.status != "answered" and row.source_quote is not None for row in result.coverage):
        result = result.model_copy(update={"coverage": [
            row.model_copy(update={"source_quote": None}) if row.status != "answered" else row
            for row in result.coverage]})
    if result.response_type == "clarify" and result.evidence_gap is not None:
        result = result.model_copy(update={"evidence_gap": None})
    return result


# 汇总证据校验、必答项覆盖和交互错误，供生成、修复与最终交付共用。
def validate_output(draft, *, validator, context, question, coverage=None):
    # 最终补答须保留首次回答的覆盖判定。
    result = validator.validate(draft=draft, context=context, question=question, coverage=coverage)
    result.errors = list(dict.fromkeys([
        *result.errors, *result.coverage_errors,
        *direct_answer_errors(question, draft), *interaction_errors(draft),
    ]))
    result.valid = result.valid and not result.errors
    return result
