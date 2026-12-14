from datetime import date
from decimal import Decimal

import pytest

from backend.app.contracts.query_plan import QueryPlanError, parse_comparison


@pytest.mark.parametrize("question", (
    "找出与明川科技有限公司签订的所有合同，比较付款期限和违约责任。",
    "请比较明川科技有限公司所有合同的付款期限和违约责任。",
    "查找与明川科技有限公司签署的合同，分别查看付款期限及违约责任。",
))
def test_acceptance_request_identifies_exact_company_and_both_topics(question):
    plan = parse_comparison(question)
    assert plan.party == "明川科技有限公司"
    assert plan.topics == ("payment", "breach")
    assert plan.minimum_amount is None and plan.expires_from is None


@pytest.mark.parametrize(("question", "topic"), (
    ("查询与甲方公司签订的合同是否自动续约及提前多久书面通知。", "renewal"),
    ("查解约条件", "termination"),
    ("合同逾期付款的违约责任是什么？", "breach"),
    ("查询与续约科技有限公司签订的合同付款期限", "payment"),
    ("查逾期支付后如何解除合同", "termination"),
))
def test_legacy_single_topics_and_contextual_payment_stay_distinct(question, topic):
    assert parse_comparison(question).topics == (topic,)


def test_explicit_comparison_supports_other_existing_topics():
    assert parse_comparison("比较续约及付款期限").topics == ("payment", "renewal")
    with pytest.raises(QueryPlanError, match="多项条款"):
        parse_comparison("付款期限或违约责任是什么？")


@pytest.mark.parametrize(("question", "minimum", "include_min", "maximum", "include_max", "currency"), (
    ("找出合同金额超过50万的合同", "500000", False, None, True, "CNY"),
    ("列出金额50万元及以上的合同", "500000", True, None, True, "CNY"),
    ("查询金额不低于五十万元的合同", "500000", True, None, True, "CNY"),
    ("找出金额大于等于HKD 500,000的合同", "500000", True, None, True, "HKD"),
    ("找出合同金额小于 1.25 万美元的合同", None, True, "12500", False, "USD"),
    ("找出合同金额在五十万元以下的合同", None, True, "500000", True, "CNY"),
    ("查询合同金额超过50万元且金额不超过100万元的合同", "500000", False, "1000000", True, "CNY"),
))
def test_amount_only_directory_queries_compile_exact_decimal_bounds(question, minimum, include_min, maximum, include_max, currency):
    plan = parse_comparison(question)
    assert plan.topics == () and plan.party is None
    assert plan.minimum_amount == (Decimal(minimum) if minimum else None)
    assert plan.maximum_amount == (Decimal(maximum) if maximum else None)
    assert plan.minimum_inclusive is include_min and plan.maximum_inclusive is include_max
    assert plan.currency == currency


def test_relevant_context_combines_company_money_date_and_topics_without_losing_units():
    plan = parse_comparison(
        "与明川科技签订的所有合同，金额超过50万且未来三个月到期，比较付款期限和违约责任。",
        today=date(2026, 1, 31),
    )
    assert plan.party == "明川科技" and plan.topics == ("payment", "breach")
    assert plan.minimum_amount == Decimal("500000") and plan.currency == "CNY"
    assert (plan.expires_from, plan.expires_to) == (date(2026, 1, 31), date(2026, 4, 30))


@pytest.mark.parametrize(("question", "end"), (
    ("查询未来三个月到期的合同", date(2027, 2, 28)),
    ("查询未来30天内到期的合同", date(2026, 12, 30)),
    ("查询接下来两周到期的合同", date(2026, 12, 14)),
))
def test_relative_expiry_ranges_cover_both_calendar_boundaries(question, end):
    plan = parse_comparison(question, today=date(2026, 11, 30))
    assert plan.topics == ()
    assert (plan.expires_from, plan.expires_to) == (date(2026, 11, 30), end)


def test_explicit_form_currency_can_resolve_unqualified_arabic_amount():
    plan = parse_comparison("查询合同金额大于500000的合同", default_currency="EUR")
    assert (plan.minimum_amount, plan.currency) == (Decimal("500000"), "EUR")


@pytest.mark.parametrize("question", (
    "查找合同金额大于500000的合同",
    "比较付款期限，合同金额超过50万泰铢",
    "比较付款期限，合同金额超过$50万",
    "比较付款期限，合同金额超过50万元或低于10万元",
    "比较付款期限，合同金额超过50万元且低于10万元",
    "比较付款期限，合同金额超过50万元且合同金额低于10万元",
    "比较付款期限，未来两个工作日到期的合同",
    "比较付款期限，未来很快到期的合同",
    "今天的天气怎么样",
))
def test_ambiguous_or_unsupported_scopes_fail_before_query(question):
    with pytest.raises(QueryPlanError):
        parse_comparison(question, today=date(2026, 11, 30))
