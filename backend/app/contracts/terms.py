"""Version-pinned review decisions and SQL predicates for exact term filters."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import Numeric, and_, cast, func, select

from ..db.contracts import ContractFieldReview, ContractVersion
from .schemas import Label, RequestModel


class ClauseCorrection(RequestModel):
    period: int | None = Field(None, ge=0, le=99999, strict=True)
    period_unit: Literal["day", "calendar_day", "business_day", "hour", "month", "year"] | None = None
    notice_period: int | None = Field(None, ge=0, le=99999, strict=True)
    notice_unit: Literal["day", "calendar_day", "business_day", "month", "year"] | None = None
    ratio_percent: Decimal | None = Field(None, ge=0, le=100, max_digits=9, decimal_places=6)
    renewal_mode: Literal["automatic", "nonautomatic", "agreement"] | None = None
    frequency: Literal["day"] | None = None
    calculation_base: Label | None = None
    condition: Label | None = None
    subject: Label | None = None
    action: Label | None = None
    stage: Label | None = None

    @model_validator(mode="after")
    def consistent(self):
        for number, unit in (("period", "period_unit"), ("notice_period", "notice_unit")):
            if ((number in self.model_fields_set) != (unit in self.model_fields_set)
                    or (getattr(self, number) is None) != (getattr(self, unit) is None)):
                raise ValueError("期限数值和单位须成对更新。")
        return self


class ClauseReview(RequestModel):
    candidate_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: Literal["confirm", "correct", "reject"]
    correction: ClauseCorrection | None = None
    previous_review: UUID | None = None

    def reviewed(self, clause):
        changes = self.correction.model_dump(mode="json", exclude_unset=True) if self.correction else {}
        if (self.action == "correct") != bool(changes):
            raise ValueError("仅修正操作需要提交修改后的字段。")
        specific = {
            "renewal": {"renewal_mode", "notice_period", "notice_unit"},
            "termination": {"notice_period", "notice_unit"},
            "breach": {"ratio_percent", "calculation_base", "frequency"},
            "payment": {"ratio_percent", "calculation_base", "stage"},
        }
        if changes.keys() - {"subject", "condition", "action", "period", "period_unit"} - specific[clause["topic"]]:
            raise ValueError("该条款不支持这项修正。")
        return {**clause, **changes}


def decisions(version_ids=None):
    review = ContractFieldReview
    position = func.row_number().over(
        partition_by=(review.version_id, review.candidate["id"].as_string()),
        order_by=(review.created_at.desc(), review.id.desc()),
    )
    stmt = select(review.id, review.version_id, review.action, review.created_at,
                  review.candidate, position.label("position")).where(review.field == "clause")
    if version_ids is not None:
        stmt = stmt.where(review.version_id.in_(version_ids))
    return stmt.subquery()


def read_reviews(session, version_ids):
    if not version_ids:
        return {}
    latest = decisions(version_ids)
    result = {}
    for row in session.execute(select(latest).where(latest.c.position == 1)):
        item = row.candidate
        result.setdefault(row.version_id, {})[item["id"]] = {
            "id": row.id, "action": row.action, "reviewed_at": row.created_at, "clause": item["reviewed"],
        }
    return result


@dataclass(frozen=True)
class TermConstraints:
    period_op: str | None = None
    days: int | None = None
    unit: str | None = None
    renewal_mode: str | None = None
    penalty_op: str | None = None
    penalty: Decimal | None = None
    daily: bool = False
    sort: str | None = None

    def active(self):
        return any((self.days is not None, self.renewal_mode, self.penalty is not None, self.sort))

    def describe(self):
        return {key: str(item) if isinstance(item, Decimal) else item
                for key, item in vars(self).items() if item is not None and item is not False}


def _compare(column, op, value):
    return {"gt": column > value, "ge": column >= value, "lt": column < value, "le": column <= value,
            "eq": column == value}[op]


def filter_terms(stmt, terms, allowed_versions):
    """Compute only over the latest decision for each candidate in a permitted version."""
    latest = decisions(allowed_versions)
    clause = latest.c.candidate["reviewed"]
    active = and_(latest.c.position == 1, latest.c.action.in_(("confirm", "correct")))
    topic = clause["topic"].as_string()

    def versions(*predicates):
        return select(latest.c.version_id).where(active, *predicates)

    if terms.renewal_mode:
        mode = clause["renewal_mode"].as_string()
        target = terms.renewal_mode
        predicate = mode == target if target != "nonautomatic" else mode.in_(("nonautomatic", "agreement"))
        stmt = stmt.where(ContractVersion.id.in_(versions(topic == "renewal", predicate)))
        # A conflicting positive and negative decision needs clarification.
        opposite = mode.in_(("nonautomatic", "agreement")) if target == "automatic" else mode == "automatic"
        stmt = stmt.where(~ContractVersion.id.in_(versions(topic == "renewal", opposite)))
    if terms.days is not None or terms.sort:
        days = clause["period"].as_integer()
        unit = clause["period_unit"].as_string()
        same_unit = unit == terms.unit if terms.unit != "day" else unit.in_(("day", "calendar_day"))
        predicates = [topic == "payment", same_unit, days.is_not(None)]
        if terms.days is not None:
            predicates.append(_compare(days, terms.period_op, terms.days))
        stmt = stmt.where(ContractVersion.id.in_(versions(*predicates)))
        if terms.sort:
            longest = (select(func.max(days)).where(active, *predicates, latest.c.version_id == ContractVersion.id)
                       .correlate(ContractVersion).scalar_subquery())
            stmt = stmt.order_by(longest.asc() if terms.sort == "asc" else longest.desc())
    if terms.penalty is not None:
        ratio = cast(clause["ratio_percent"].as_string(), Numeric(10, 6))
        predicates = [topic == "breach", _compare(ratio, terms.penalty_op, terms.penalty)]
        if terms.daily:
            predicates.append(clause["frequency"].as_string() == "day")
        stmt = stmt.where(ContractVersion.id.in_(versions(*predicates)))
    return stmt


_OPS = {"超过": "gt", "大于": "gt", ">": "gt", "高于": "gt", "不少于": "ge", "不低于": "ge",
        "至少": "ge", "以上": "ge", ">=": "ge", "不超过": "le", "至多": "le", "以下": "le", "<=": "le",
        "少于": "lt", "小于": "lt", "<": "lt", "低于": "lt", "等于": "eq", "为": "eq", "=": "eq"}
_OP = "|".join(sorted(_OPS, key=len, reverse=True))
_PAY = re.compile(rf"(?:付款|支付|账期)(?:期限|周期|时间|天数)?\s*({_OP})?\s*(\d{{1,5}})\s*个?(工作日|自然日|日历日|日|天)(以上|以下)?")
_PENALTY = re.compile(rf"(?:违约金(?:比例|率)?(?:为|按)?|每天|每日|按日)\s*(?:每天|每日|按日)?\s*({_OP})?\s*"
                      r"((?:百分|千分|万分)之[一二三四五六七八九十百零两〇0-9]+|\d+(?:\.\d+)?[%‰])(以上|以下)?")
_SORT = re.compile(r"(?:按|根据)(?:最长)?付款期限(?:从长到短|从短到长|升序|降序|排序)")


def parse_terms(text):
    from .structured import ratio_percent

    kwargs = {}
    pay = list(_PAY.finditer(text))
    penalty = list(_PENALTY.finditer(text)) if "违约金" in text else []
    if len(pay) > 1 or len(penalty) > 1:
        raise ValueError("请分别查询同一条款的多个界限。")
    if pay:
        op, raw, unit, suffix = pay[0].groups()
        if op and suffix:
            raise ValueError("请仅指定一个付款期限界限。")
        kwargs.update(days=int(raw), period_op=_OPS[op or suffix or "="],
                      unit="business_day" if unit == "工作日" else "calendar_day" if unit in {"自然日", "日历日"} else "day")
    if sort := _SORT.search(text):
        kwargs.update(sort="asc" if re.search("从短到长|升序", sort.group()) else "desc")
        kwargs.setdefault("unit", "day")
    if penalty:
        op, raw, suffix = penalty[0].groups()
        percent = Decimal(raw[:-1]) / 10 if raw.endswith("‰") else ratio_percent(raw)
        if percent is None or Decimal(percent) > 100 or (op and op != "为" and suffix):
            raise ValueError("请明确违约金比例及比较界限。")
        kwargs.update(penalty=Decimal(percent), penalty_op=_OPS[suffix or op or "="],
                      daily=bool(re.search(r"每天|每日|按日", text)))
    if not re.search("是否|会不会|能否|有无|可否|怎么|如何|多久", text):
        if re.search(r"(?:明确|规定|约定|筛选|哪些合同|只看|选择|含有|包含|且|查询|找出|列出|不会).{0,5}(?:不|不再|不得)自动续|不自动续(?:约|签|期|租(?!金|费|价|款))的合同", text):
            kwargs["renewal_mode"] = "nonautomatic"
        elif re.search(r"(?:明确|规定|约定|筛选|哪些合同|只看|选择|含有|包含|且|查询|找出|列出)(?:了|有|会|可)?自动续(?:约|签|期|租(?!金|费|价|款))|自动续(?:约|签|期|租(?!金|费|价|款))(?:条款)?的合同", text):
            kwargs["renewal_mode"] = "automatic"
    if kwargs and re.search("或者|或是|或(?=付款|违约|自动|不自动)", text):
        raise ValueError("请将二选一的条款条件拆分查询。")
    return TermConstraints(**kwargs)
