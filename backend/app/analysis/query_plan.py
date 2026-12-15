from __future__ import annotations

import calendar
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo

from ..contracts.terms import TermConstraints, parse_terms
from ..retrieval.search import (
    is_breach_question,
    is_payment_question,
    is_renewal_question,
    is_termination_question,
)

ClauseTopic = Literal["payment", "renewal", "termination", "breach"]


class QueryPlanError(ValueError):
    """The natural-language request cannot be mapped to authorized query inputs."""


@dataclass(frozen=True, slots=True)
class ComparisonPlan:
    topics: tuple[ClauseTopic, ...]
    party: str | None = None
    minimum_amount: Decimal | None = None
    minimum_inclusive: bool = True
    maximum_amount: Decimal | None = None
    maximum_inclusive: bool = True
    currency: str | None = None
    expires_from: date | None = None
    expires_to: date | None = None
    terms: TermConstraints = field(default_factory=TermConstraints)


_REQUEST_PREFIX = re.compile(r"^\s*(?:(?:请|帮我|找出|查找|筛选|查询|检索|搜索|比较|对比|查看|列出)\s*)+")
_SIGNED_WITH = re.compile(r"(?:与|和|跟)\s*(?P<party>[^，。？！、,;\n]{1,80}?)\s*(?:签订|签署|签了)")
_PARTY_CONTRACTS = re.compile(
    r"^\s*(?P<party>[^，。？！、,;\n]{1,80}?)\s*的(?:所有|全部)?合同"
    r"|^\s*(?P<organization>[^，。？！、,;\n]{1,70}?(?:公司|集团|事务所|银行))\s*(?:的)?(?:所有|全部)?合同"
)
_SCOPE_MODIFIERS = re.compile(r"^(?:哪些|全部|所有|未来|接下来|合同金额|金额|到期|人民币|高于|低于|超过|不到)")
_MULTI_REQUEST = re.compile(r"比较|对比|分别|同时|一并|并列|\bcompar(?:e|ison)\b", re.IGNORECASE)
_PAYMENT_DEFAULT_CONTEXT = re.compile(r"(?:逾期|迟延|延迟|未按期|未按时|未及时|未足额|拖欠|未)(?:向.{1,8}?)?(?:付款|支付)")
_PAYMENT_TERMS = re.compile(
    r"付款(?:条款|期限|时间|方式|条件|安排|计划|节点)|支付(?:期限|时间|方式|条件|安排)|起算|到账|何时(?:付款|支付)|(?:付款|支付)和"
)
_TOPIC_MATCHERS: tuple[tuple[ClauseTopic, Callable[[str], bool]], ...] = (
    ("payment", is_payment_question), ("renewal", is_renewal_question),
    ("termination", is_termination_question), ("breach", is_breach_question),
)

_CURRENCIES = {
    "人民币": "CNY", "RMB": "CNY", "CNY": "CNY", "¥": "CNY",
    "美元": "USD", "USD": "USD", "US$": "USD",
    "港元": "HKD", "港币": "HKD", "HKD": "HKD", "HK$": "HKD",
    "欧元": "EUR", "EUR": "EUR", "€": "EUR",
    "英镑": "GBP", "GBP": "GBP", "£": "GBP",
    "日元": "JPY", "JPY": "JPY", "新加坡元": "SGD", "SGD": "SGD",
    "澳元": "AUD", "AUD": "AUD", "加元": "CAD", "CAD": "CAD",
    "韩元": "KRW", "KRW": "KRW", "瑞士法郎": "CHF", "CHF": "CHF",
}
_CURRENCY_TOKEN = "(?:" + "|".join(re.escape(token) for token in _CURRENCIES) + r"|\$)(?![A-Za-z])"
_CHINESE_DIGITS = "零〇一二两三四五六七八九"
_CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000}
_NUMBER = rf"(?:[0-9]{{1,18}}(?:,[0-9]{{3}})*(?:\.[0-9]{{1,4}})?|[{_CHINESE_DIGITS}十百千]{{1,16}})"
_AMOUNT_FIELD = (
    r"(?:(?:含税)?(?:合同(?:总)?金额|合同总价|合同价款)|"
    r"(?<!违约)(?<!违约金)(?<!赔偿)(?<!付款)(?<!支付)(?<!发票)(?<!结算)(?:总金额|金额))"
)
_BOUND_PREFIX = r"大于等于|大于或等于|小于等于|小于或等于|不得低于|不少于|不低于|不小于|不超过|不高于|至少|至多|最多|大于|高于|超过|小于|低于|少于|不足|不到|>=|<=|>|<|达到|满|在"
_BOUND_SUFFIX = r"及以上|及以下|以上|以下|起"
_SCOPED_AMOUNT = re.compile(
    rf"{_AMOUNT_FIELD}\s*(?P<operator>{_BOUND_PREFIX})?\s*"
    rf"(?P<prefix>{_CURRENCY_TOKEN})?\s*(?P<number>{_NUMBER})\s*(?P<scale>亿|万)?\s*"
    rf"(?P<suffix>{_CURRENCY_TOKEN}|元)?\s*(?P<suffix_operator>{_BOUND_SUFFIX})?"
    rf"(?![\d亿万元]|[.,]\d|\s*(?:‰|%|(?:天|日|月|年|周)内))",
    re.IGNORECASE,
)
_AMOUNT_INTENT = re.compile(rf"{_AMOUNT_FIELD}\s*(?:{_BOUND_PREFIX}|等于|=|介于|约为)", re.IGNORECASE)
_UNKNOWN_CURRENCY = re.compile(r"(?:印尼盾|台币|台幣|泰铢|卢布|比索|迪拉姆|里拉|铢|[A-Z]{3}(?![A-Za-z]))", re.IGNORECASE)
_SCALES = {None: 1, "万": 10000, "亿": 100000000}
_LOWER = frozenset(("大于", "高于", "超过", ">", "大于等于", "大于或等于", "不得低于", "不少于", "不低于", "不小于", "至少", ">=", "达到", "满", "以上", "及以上", "起"))
_INCLUSIVE = frozenset(("大于等于", "大于或等于", "小于等于", "小于或等于", "不得低于", "不少于", "不低于", "不小于", "不超过", "不高于", "至少", "至多", "最多", ">=", "<=", "达到", "满", "以上", "及以上", "以下", "及以下", "起"))

_RELATIVE_EXPIRY = re.compile(
    rf"(?:未来|接下来|今后|从今天起)\s*(?P<value>[0-9]{{1,7}}|[{_CHINESE_DIGITS}十百千]{{1,12}})"
    r"\s*(?:个\s*)?(?P<unit>工作日|天|日|周|星期|月|年)\s*(?:之?内)?\s*(?:将要?|即将)?\s*到期"
)
_EXPIRY_INTENT = re.compile(r"(?:未来|接下来|今后|从今天起)[^，。;！？,!?;\n]{0,34}到期")
_ALTERNATIVE_FILTER = re.compile(r"或者|或是|\bor\b|或(?=在|低于|高于|超过|不到|金额|合同金额|未来|接下来|于|到期)", re.IGNORECASE)


def _party_scope(question: str) -> tuple[str | None, str]:
    trimmed = _REQUEST_PREFIX.sub("", question)
    signed = _SIGNED_WITH.search(trimmed)
    match = signed or _PARTY_CONTRACTS.search(trimmed)
    if match is None:
        return None, question
    group = "party" if match.group("party") is not None else "organization"
    party = match.group(group).strip()
    if not party or (not signed and (
        _AMOUNT_INTENT.search(party) or _EXPIRY_INTENT.search(party) or _SCOPE_MODIFIERS.search(party)
        or (not re.search(r"(?:公司|集团|事务所|银行)$", party) and re.search(
            r"^(?:包含|含有|明确|付款|按付款|支付|违约|每[天日]|(?:不)?自动续|约定|所有|金额|保密|即将)", party))
    )):
        return None, question
    start, end = match.span(group)
    return party, trimmed[:start] + " " + trimmed[end:]


def _small_integer(raw: str) -> int:
    if raw.isascii() and raw.isdigit():
        return int(raw)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if all(character in digits for character in raw):
        return int("".join(str(digits[character]) for character in raw))
    count = 0
    pending = None
    previous_unit = 10000
    for index, character in enumerate(raw):
        if character in digits:
            if pending not in (None, 0):
                raise QueryPlanError("请用阿拉伯数字明确金额或期限。")
            pending = digits[character]
            continue
        unit = _CHINESE_UNITS[character]
        if unit >= previous_unit or pending == 0 or (pending is None and (index or unit != 10)):
            raise QueryPlanError("请用阿拉伯数字明确金额或期限。")
        count += (pending if pending is not None else 1) * unit
        previous_unit, pending = unit, None
    if pending and previous_unit > 10 and "零" not in raw and "〇" not in raw:
        raise QueryPlanError("请用阿拉伯数字明确金额或期限。")
    return count + (pending or 0)


def _money(raw: str, scale: str | None) -> Decimal:
    try:
        if raw[0].isascii():
            if "," in raw and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", raw):
                raise QueryPlanError("金额的千位分隔符格式有误。")
            number = Decimal(raw.replace(",", ""))
        else:
            number = Decimal(_small_integer(raw))
        amount = number * _SCALES[scale]
    except InvalidOperation as exc:
        raise QueryPlanError("金额格式有误。") from exc
    if amount > Decimal("9999999999999999.99") or amount != amount.quantize(Decimal("0.01")):
        raise QueryPlanError("金额超出支持范围，或小数超过两位。")
    return amount


def _resolve_currency(prefix: str | None, suffix: str | None, scale: str | None, default_currency: str | None) -> str:
    tokens = [token.upper() for token in (prefix, suffix) if token and token != "元"]
    if "$" in tokens:
        raise QueryPlanError("请写明美元、港币等币种，单独的 $ 无法确定币种。")
    currencies = {_CURRENCIES[token] for token in tokens}
    if len(currencies) > 1:
        raise QueryPlanError("请为同一金额使用一致的币种。")
    if currencies:
        return currencies.pop()
    if suffix == "元" or scale == "万":
        return "CNY"
    if default_currency:
        return default_currency
    raise QueryPlanError("请同时写明筛选金额和币种，例如人民币 50 万元。")


def _use_amount_filter(question: str, default_currency: str | None) -> dict:
    amounts = []
    for match in _SCOPED_AMOUNT.finditer(question):
        operator = match.group("operator")
        suffix_operator = match.group("suffix_operator")
        if operator in (None, "在"):
            operator = suffix_operator
        elif suffix_operator and (operator in _LOWER) != (suffix_operator in _LOWER):
            raise QueryPlanError("金额上限和下限的表达有冲突。")
        if not operator:
            continue
        if _UNKNOWN_CURRENCY.match(question[match.end():].lstrip()):
            raise QueryPlanError("请写明支持的币种，例如人民币、美元或港币。")
        amounts.append((
            match.span(), operator,
            _money(match.group("number"), match.group("scale")),
            _resolve_currency(match.group("prefix"), match.group("suffix"), match.group("scale"), default_currency),
        ))
    for intent in _AMOUNT_INTENT.finditer(question):
        if not any(start <= intent.start() < end for (start, end), *_ in amounts):
            raise QueryPlanError("请明确金额筛选条件，例如合同金额超过人民币50万元。")
    if not amounts:
        return {}
    currencies = {currency for _, _, _, currency in amounts}
    if len(currencies) != 1:
        raise QueryPlanError("同一次金额筛选需要使用同一币种。")
    for (_, end), _, _, _ in amounts:
        if re.match(rf"\s*(?:以及|并且|同时|且|并|和|、|-|~|至|到)?\s*(?:{_BOUND_PREFIX})?\s*{_NUMBER}", question[end:]):
            raise QueryPlanError("请在另一项金额边界前也写合同金额。")
    lowers = [(value, operator in _INCLUSIVE) for _, operator, value, _ in amounts if operator in _LOWER]
    uppers = [(value, operator in _INCLUSIVE) for _, operator, value, _ in amounts if operator not in _LOWER]
    minimum, min_inclusive = max(lowers, key=lambda item: (item[0], not item[1])) if lowers else (None, True)
    maximum, max_inclusive = min(uppers) if uppers else (None, True)
    if minimum is not None and maximum is not None and (
        minimum > maximum or minimum == maximum and not (min_inclusive and max_inclusive)
    ):
        raise QueryPlanError("金额上限与下限没有交集。")
    return {"minimum_amount": minimum, "minimum_inclusive": min_inclusive,
            "maximum_amount": maximum, "maximum_inclusive": max_inclusive, "currency": currencies.pop()}


def _use_expiry_filter(question: str, today: date | None) -> dict:
    matches = list(_RELATIVE_EXPIRY.finditer(question))
    if not matches and not _EXPIRY_INTENT.search(question):
        return {}
    if len(matches) != 1 or matches[0].group("unit") == "工作日":
        raise QueryPlanError("请用天、周、月或年给出一个明确的到期范围，或在筛选栏选择日期。")
    value = _small_integer(matches[0].group("value"))
    if not value:
        raise QueryPlanError("未来到期范围必须大于零。")
    unit = matches[0].group("unit")
    start = today if today is not None else datetime.now(ZoneInfo("Asia/Shanghai")).date()
    try:
        if unit in ("月", "年"):
            year, month = divmod(12 * start.year + start.month - 1 + value * (12 if unit == "年" else 1), 12)
            day = min(start.day, calendar.monthrange(year, month + 1)[1])
            end = date(year, month + 1, day)
        else:
            end = start + timedelta(days=value * (7 if unit in ("周", "星期") else 1))
    except (ValueError, OverflowError) as exc:
        raise QueryPlanError("到期范围超出支持的日期。") from exc
    return {"expires_from": start, "expires_to": end}


def parse_comparison(question: str, *, today: date | None = None, default_currency: str | None = None,
                     defer_topics: bool = False) -> ComparisonPlan:
    """Interpret only recognized comparison topics and exact directory filters."""
    party, relevant = _party_scope(question)
    relevant = unicodedata.normalize("NFKC", relevant)
    try:
        terms = parse_terms(relevant)
    except ValueError as exc:
        raise QueryPlanError(str(exc)) from exc
    matches: dict[ClauseTopic, bool] = {topic: matcher(relevant) for topic, matcher in _TOPIC_MATCHERS}
    if terms.penalty is not None:
        matches["breach"] = True
    if terms.days is not None or terms.sort:
        matches["payment"] = True
    if terms.renewal_mode:
        matches["renewal"] = True
    if matches["payment"] and (matches["breach"] or matches["termination"]) and (
        _PAYMENT_DEFAULT_CONTEXT.search(relevant) and not _PAYMENT_TERMS.search(relevant)
    ):
        matches["payment"] = False
    topics: tuple[ClauseTopic, ...] = tuple(topic for topic, found in matches.items() if found)
    if not defer_topics and len(topics) > 1 and not _MULTI_REQUEST.search(question) and not terms.active():
        raise QueryPlanError("请用比较或分别查询明确要查看的多项条款。")
    amount = _use_amount_filter(relevant, default_currency)
    expiry = _use_expiry_filter(relevant, today)
    if (amount or expiry) and _ALTERNATIVE_FILTER.search(relevant):
        raise QueryPlanError("筛选条件请明确为同时满足，或分别查询。")
    if not defer_topics and not (topics or party or amount or expiry):
        raise QueryPlanError("请输入合同筛选条件，或查询付款、续约、解除及违约责任条款。")
    return ComparisonPlan(topics=topics, party=party, terms=terms, **amount, **expiry)
