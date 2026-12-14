from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ...documents.policy_metadata import policy_label
from ..context.builder import BuiltContext
from ..temporal import expand_omitted_years
from .calculation_service import CalculationError, compute
from .coverage import coverage_errors
from .models import AnswerDraft, GeneratedDraft, GenerationAnswerDraft

FACT_PATTERN = re.compile(
    r"""
    (?P<date>
        (?<!\d)
        \d{4}
        (?:
            年\d{1,2}月\d{1,2}日
            |
            [-/]\d{1,2}[-/]\d{1,2}
        )
        (?!\d)
    )
    |
    (?P<percent>
        (?<![\d.])
        -?\d+(?:,\d{3})*(?:\.\d+)?
        %
    )
    |
    (?P<number>
        (?<![\d.])
        -?\d+(?:,\d{3})*(?:\.\d+)?
        (?![\d.%])
    )
    """,
    flags=re.VERBOSE,
)

# 带连字符的记录或文档编号按完整标识符校验。
# 只允许提及引用中的标识符，或问题中已有的标识符。
# 标识符里的数字不能作为定量事实的证据。
IDENTIFIER_PATTERN = re.compile(r'(?<![A-Za-z0-9-])[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+(?![A-Za-z0-9-])')


def identifiers(text):
    return {m.group() for m in IDENTIFIER_PATTERN.finditer(text) if re.search(r'\d', m.group())}


def without_identifiers(text, allowed):
    return IDENTIFIER_PATTERN.sub(lambda m: ' ' if m.group() in allowed else m.group(), text)


def without_bound_filenames(text, names):
    """An exact, standalone cited filename is an identity, never a quantity."""
    for name in sorted({name for name in names if name}, key=len, reverse=True):
        if re.search(r'\.[A-Za-z][A-Za-z0-9]*$', name):
            text = re.sub(r'(?<![\w.-])' + re.escape(name) + r'(?![\w.-])', ' ', text)
    return text


def without_bound_citation_labels(text, citations):
    """Reference labels are not quantities; only exempt this claim's bindings.

    Do not match prefixes, revisions, selectors or an attached measurement.
    The source IDs themselves still undergo the normal existence check.
    """
    for citation in sorted(set(citations), key=len, reverse=True):
        if not re.fullmatch(r'(?:资料|业务)[1-9][0-9]*', citation):
            continue
        text = re.sub(
            re.escape(citation)
            + r'(?![0-9A-Za-z_.#]|\s*(?:件|次|小时|分钟|秒|天|元|%|毫米|厘米|米|克|千克)|\s*(?:至|到|[-~～])\s*\d)',
            ' ', text)
    return text


@dataclass
class ValidationResult:
    valid: bool
    errors: list[str] = field(
        default_factory=list
    )
    coverage_errors: list[str] = field(default_factory=list)


def interaction_errors(draft):
    errors = []
    if not isinstance(draft, GenerationAnswerDraft):
        return errors
    if draft.response_type == "clarify":
        if draft.answerable or draft.claims or draft.evidence_gap or not draft.missing_fields or not draft.clarification_questions:
            errors.append("澄清须说明缺失条件并直接追问，且不能包含已回答结论或补查动作")
        elif any(not value.strip() for value in draft.missing_fields + draft.clarification_questions):
            errors.append("澄清条件及问题不能为空白")
    elif draft.missing_fields or draft.clarification_questions:
        errors.append("非澄清结果不应携带待补条件或追问")
    if draft.response_type == "answer" and not draft.answerable or draft.response_type == "refuse" and draft.answerable:
        errors.append("回答类型与可回答性矛盾")
    return errors


# 接收本轮问题、来源与草稿，按校验规则核对引用、数值和必答项，并返回具体错误。
class AnswerValidator:
    def validate(
        self,
        *,
        draft: AnswerDraft | GeneratedDraft,
        context: BuiltContext,
        question: str = "",
        coverage: list[str] | None = None,
    ) -> ValidationResult:
        errors = interaction_errors(draft)
        # 交付时沿用首次回答的覆盖判定。
        if coverage is not None:
            coverage_failures = list(coverage)
        else:
            coverage_failures = coverage_errors(draft, question, context) if isinstance(draft, GenerationAnswerDraft) else []
        errors.extend(coverage_failures)

        item_map = {item.citation_id: item for item in context.items}
        allowed_ids = set(item_map)
        question_facts = self._extract_numeric_facts(
            expand_omitted_years(without_identifiers(
                without_bound_citation_labels(without_bound_filenames(question,
                    [getattr(item, 'document_name', '') for item in context.items]), allowed_ids), identifiers(question)))
        )

        if not draft.answerable:
            if draft.claims:
                errors.append(
                    "拒答结果不应同时包含确定性结论"
                )

            return ValidationResult(
                valid=not errors,
                errors=errors,
                coverage_errors=coverage_failures,
            )

        if not draft.claims:
            errors.append(
                "可回答结果至少需要一个结论"
            )

        for claim_index, claim in enumerate(
            draft.claims,
            start=1,
        ):
            if getattr(claim, "source_unit", None) is not None:
                errors.append(f"第{claim_index}个原文条目不存在或未完成本轮来源绑定")
                continue
            if not claim.citations:
                errors.append(
                    f"第{claim_index}个结论没有引用"
                )
                continue

            invalid_ids = [
                citation_id
                for citation_id in claim.citations
                if citation_id not in allowed_ids
            ]

            if invalid_ids:
                errors.append(
                    f"第{claim_index}个结论包含"
                    f"不存在的引用：{invalid_ids}"
                )
                continue

            if claim.calculation is not None:
                try:
                    calculation = compute(claim, context, question)
                    if claim.text != calculation.rendered_text:
                        errors.append(f"第{claim_index}个计算结论不是程序生成的受控表达")
                except CalculationError as exc:
                    errors.append(f"第{claim_index}个计算结论校验失败：{exc}")
                # 只有程序渲染的计算结论可以跳过原文数字匹配。
                # 直接陈述的结论仍走原有校验流程。
                continue

            filenames = [getattr(item_map[key], 'document_name', '') for key in claim.citations]
            cited_text = without_bound_filenames("\n".join(
                item_map[citation_id].content + "\n" + policy_label(item_map[citation_id].policy)
                for citation_id in claim.citations
            ), filenames)

            cited_identifiers = identifiers(cited_text)
            identity_sources = cited_identifiers | identifiers(question)
            for citation_id in claim.citations:
                identity_sources |= identifiers(getattr(item_map[citation_id], 'document_name', ''))
            unknown_identifiers = identifiers(claim.text) - identity_sources
            if unknown_identifiers:
                errors.append(f"第{claim_index}个结论中的完整标识缺少对应引用支持：{sorted(unknown_identifiers)}")
            claim_facts = self._extract_numeric_facts(without_identifiers(
                without_bound_citation_labels(without_bound_filenames(claim.text, filenames), claim.citations), identity_sources))
            evidence_facts = self._extract_numeric_facts(
                without_identifiers(without_bound_citation_labels(cited_text, allowed_ids), cited_identifiers)
            )

            # 按单条结论核对数值，只使用其引用内容和该路径允许的提问数值。
            unsupported_facts = sorted(
                claim_facts
                - evidence_facts
                - question_facts
            )

            if unsupported_facts:
                readable_facts = [
                    self._display_fact(fact)
                    for fact in unsupported_facts
                ]

                errors.append(
                    f"第{claim_index}个结论中的数字或日期"
                    f"缺少证据支持：{readable_facts}"
                )

        return ValidationResult(
            valid=not errors,
            errors=errors,
            coverage_errors=coverage_failures,
        )

    @classmethod
    def _extract_numeric_facts(
        cls,
        text: str,
    ) -> set[str]:
        # 将全角数字、全角百分号等转换为半角形式
        normalized_text = unicodedata.normalize(
            "NFKC",
            text,
        )

        facts: set[str] = set()

        for match in FACT_PATTERN.finditer(
            normalized_text
        ):
            fact_type = match.lastgroup

            if fact_type is None:
                continue

            raw_value = match.group(fact_type)

            if fact_type == "date":
                facts.add(
                    cls._normalize_date(raw_value)
                )
            elif fact_type == "percent":
                number = raw_value.removesuffix("%")
                facts.add(
                    "percent:"
                    + cls._normalize_decimal(number)
                )
            else:
                facts.add(
                    "number:"
                    + cls._normalize_decimal(raw_value)
                )

        return facts

    @staticmethod
    def _normalize_decimal(value: str) -> str:
        decimal_value = Decimal(
            value.replace(",", "")
        )

        normalized = format(
            decimal_value.normalize(),
            "f",
        )

        # Decimal("-0") 统一成 "0"
        if decimal_value == 0:
            return "0"

        return normalized

    @staticmethod
    def _normalize_date(value: str) -> str:
        normalized = (
            value.replace("年", "-")
            .replace("月", "-")
            .replace("日", "")
            .replace("/", "-")
        )

        year, month, day = normalized.split("-")

        try:
            # 同时检查 2 月 30 日等非法日期。
            parsed = date(
                int(year),
                int(month),
                int(day),
            )
        except ValueError:
            # 模型生成非法日期时不能让问答接口崩溃。
            # 保留标准化原值，使其只能与证据中的
            # 同一个非法日期匹配。
            return f"invalid-date:{normalized}"

        return f"date:{parsed.isoformat()}"

    @staticmethod
    def _display_fact(fact: str) -> str:
        fact_type, value = fact.split(":", 1)

        if fact_type == "percent":
            return f"{value}%"

        if fact_type == "date":
            return value

        return value
