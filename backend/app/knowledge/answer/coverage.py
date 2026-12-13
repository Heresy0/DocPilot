"""Low-cost question anchors and structural coverage, not a semantic judge.

Q anchors come only from the user question. E facets come from unambiguous,
authorized condition tables. No extra planning/retrieval/model call is made.
"""
import json
import re
from dataclasses import dataclass

from .models import EvidenceCoverage, GenerationAnswerDraft
from .condition_requirements import condition_requirements


@dataclass(frozen=True)
class QuestionRequirement:
    id: str
    text: str
    citation_id: str | None = None


def question_requirements(question: str, context=None) -> list[QuestionRequirement]:
    # 按有限的句法边界确定问题锚点，不做领域或语义拆分。
    # 问句较长时，将剩余部分合并，避免遗漏用户的问题。
    parts = [part.strip() for part in re.findall(r"[^？?；;\n]+[？?；;]?", question) if part.strip()]
    anchored = []
    for part in parts:
        premise = re.match(r'^(?:均为|均按|全部为|时间(?:均)?为|时区(?:均)?为|币种(?:均)?为|单位(?:均)?为|假设|前提是)', part)
        asks = re.search(r'[？?]|什么|多少|多久|是否|如何|怎么|哪里|何时|请(?:说明|列出|计算)|解释|比较', part)
        if anchored and premise and not asks:
            anchored[-1] += ' ' + part
        else:
            anchored.append(part)
    parts = anchored
    if not parts and question.strip():
        parts = [question.strip()]
    if len(parts) > 8:
        parts = parts[:7] + ["\n".join(parts[7:])]
    anchors = [QuestionRequirement(f"Q{index}", text) for index, text in enumerate(parts, 1)]
    # 保留规划器建议，但 Q/E 必答项仍须满足。
    from ..query_planner import current_query_plan
    plan = current_query_plan()
    planned = [QuestionRequirement(f"P{index}", row.question)
               for index, row in enumerate(plan.subquestions, 1)] if plan else []
    return anchors + planned + [QuestionRequirement(f"E{index}", row.text, row.citation_id)
                      for index, row in enumerate(condition_requirements(question, context), 1)]


def requirement_prompt(question: str, context=None) -> str:
    return json.dumps([dict(id=row.id, question=row.text,
                           **({'auxiliary': True} if row.id.startswith('P') else {}),
                           **({'source': row.citation_id} if row.citation_id else {}))
                       for row in question_requirements(question, context)],
                      ensure_ascii=False)


def _coverage_issues(draft: GenerationAnswerDraft, question: str, context=None):
    requirements = {row.id: row for row in question_requirements(question, context)}
    planned = {key for key in requirements if key.startswith('P')}
    expected = set(requirements) - planned
    actual = {row.requirement_id for row in draft.coverage}
    auxiliary = planned | {key for key in actual if key.startswith('P')}
    errors, warnings = [], []
    if draft.answerable and draft.evidence_gap is not None:
        errors.append("可回答结果不能同时声明证据缺口")
    if expected - actual:
        errors.append("缺少必答问题的覆盖记录：" + "、".join(sorted(expected - actual)))
    if actual - set(requirements) - auxiliary:
        errors.append("包含不存在的必答问题编号：" + "、".join(sorted(actual - set(requirements) - auxiliary)))
    if actual & auxiliary - planned:
        warnings.append("包含不存在的辅助计划编号：" + "、".join(sorted(actual & auxiliary - planned)))
    if planned - actual:
        warnings.append("缺少辅助计划的覆盖记录：" + "、".join(sorted(planned - actual)))
    seen = set()
    for row in draft.coverage:
        issues = warnings if row.requirement_id in auxiliary else errors
        key = (row.requirement_id, re.sub(r"\s+", "", row.aspect))
        if not key[1] or key in seen:
            issues.append("必答要点为空或重复：" + row.requirement_id)
        seen.add(key)
        indices = row.claim_indices
        if len(indices) != len(set(indices)) or any(index > len(draft.claims) for index in indices):
            issues.append("必答要点关联了重复或不存在的结论：" + row.requirement_id)
        if row.status == "answered":
            if not indices or not draft.answerable or row.missing_information is not None:
                issues.append("已回答要点缺少结论或与拒答状态矛盾：" + row.requirement_id)
            required = requirements.get(row.requirement_id)
            if required and required.citation_id and not any(
                    required.citation_id in draft.claims[index - 1].citations
                    for index in indices if 1 <= index <= len(draft.claims)):
                issues.append("条件要点缺少对应原文引用：" + row.requirement_id)
        elif indices or not (row.missing_information or "").strip():
            issues.append("未回答要点必须说明缺口且不能关联结论：" + row.requirement_id)
        if draft.answerable and row.status != "answered":
            issues.append("仍有未回答必答要点，不能标为完整可回答：" + row.requirement_id)
    return errors, warnings


def coverage_errors(draft: GenerationAnswerDraft, question: str, context=None) -> list[str]:
    return _coverage_issues(draft, question, context)[0]


def _quote_warnings(draft: GenerationAnswerDraft, context=None) -> list[str]:
    """Diagnostic metadata only; never reject claims or trigger model repair."""
    warnings = []
    for row in draft.coverage:
        if not isinstance(row, EvidenceCoverage):
            continue
        quote = re.sub(r'\s+', '', row.source_quote or '')
        if row.status == 'answered' and not quote:
            warnings.append('已回答要点缺少原文摘录：' + row.requirement_id)
        elif quote and context is not None:
            cited = {citation for index in row.claim_indices if 1 <= index <= len(draft.claims)
                     for citation in draft.claims[index - 1].citations}
            candidates = [item for item in context.items
                          if row.status != 'answered' or item.citation_id in cited]
            if not any(quote in re.sub(r'\s+', '', item.content) for item in candidates):
                warnings.append('原文摘录不在对应引用资料中：' + row.requirement_id)
    return warnings


def coverage_snapshot(draft: GenerationAnswerDraft, question: str, context=None) -> dict:
    errors, warnings = _coverage_issues(draft, question, context)
    return dict(requirements=json.loads(requirement_prompt(question, context)),
                coverage=[row.model_dump() for row in draft.coverage], errors=errors,
                plan_warnings=warnings, quote_warnings=_quote_warnings(draft, context),
                structurally_complete=draft.answerable and not errors,
                limitation="Quote diagnostics are non-blocking; required-point selection and semantic completeness still need independent review.")
