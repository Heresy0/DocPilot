from decimal import Decimal

import pytest

from backend.app.contracts.models import ContractChunk
from backend.app.contracts.query_plan import parse_comparison, QueryPlanError
from backend.app.contracts.structured import extract_structured


def test_terms_and_ratios_are_grounded():
    text = """软件许可协议
合同编号：HT-2026-B11
甲方应在验收后45日内支付合同总金额的90%。
甲方应在质保期届满后十个工作日内结清尾款。
除非双方提前30日书面通知，否则本合同自动续约一年。
乙方可以提前15日书面通知解除本合同。
乙方逾期交货应每日按合同金额的千分之一支付违约金。"""
    result = extract_structured([ContractChunk(id="a", page=6, text=text)])
    assert result["fields"]["number"][0]["value"] == "HT-2026-B11"
    assert result["fields"]["kind"][0]["value"] == "license"
    first, last, renewal, ending, default = result["clauses"]
    assert (first["period"], first["ratio_percent"], first["calculation_base"]) == (45, "90", "合同总金额")
    assert (last["stage"], last["period"], last["period_unit"]) == ("尾款", 10, "business_day")
    assert (renewal["renewal_mode"], renewal["notice_period"], renewal["period"]) == ("automatic", 30, 1)
    assert ending["topic"] == "termination" and ending["notice_period"] == 15
    assert (default["ratio_percent"], default["frequency"]) == ("0.1", "day")
    assert all(c["source"]["text"] in text and c["source"]["page"] == 6 for c in result["clauses"])


@pytest.mark.parametrize(("question", "mode"), [
    ("哪些合同明确不自动续约？", "nonautomatic"), ("这些合同是否自动续约？", None),
    ("筛选包含自动续约条款的合同", "automatic"),
])
def test_distinguish_question_from_filters(question, mode):
    assert parse_comparison(question).terms.renewal_mode == mode


def test_joint_filter_resolves_all_bounds():
    plan = parse_comparison("找出与远帆公司签订的合同中，付款期限超过30天、合同金额超过50万元且包含自动续约条款的合同")
    assert plan.party == "远帆公司" and plan.minimum_amount == Decimal(500000)
    assert plan.terms.describe() == {"days": 30, "period_op": "gt", "unit": "day", "renewal_mode": "automatic"}
    penalty = parse_comparison("哪些合同约定了每日千分之一以上的违约金？")
    assert penalty.terms.penalty == Decimal("0.1") and penalty.terms.penalty_op == "ge" and penalty.terms.daily
    assert parse_comparison("按付款期限从短到长排序").terms.sort == "asc"
    with pytest.raises(QueryPlanError):
        parse_comparison("付款期限超过20日或付款期限小于10日")


def test_held_field_corpus_retains_exact_citations_and_no_spurious_roles():
    from scripts.contract_fields_eval import evaluate
    metrics = evaluate()["metrics"]
    assert metrics["field_recall"]["passed"] >= 31
    assert metrics["field_precision"]["passed"] == metrics["field_precision"]["total"]
    assert metrics["citations"]["passed"] == metrics["citations"]["total"]
    assert metrics["no_false_clause"]["passed"] >= 9
    raw = ContractChunk(id="fields", text="采购方：公司甲\n供货方：公司乙\n合同金额：壹佰贰万元整")
    assert not extract_structured([raw])["fields"]


def test_parser_preserves_pdf_table_row_anchor_and_clause_boundaries(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.app.contracts import document_ingest as ingest
    page = SimpleNamespace(number=7, text="第一条 总则\n第二条 付款", tables=[["甲方 | 远帆集团", "乙方 | 新月商贸"]])
    monkeypatch.setattr(ingest, "PdfReader", lambda _: SimpleNamespace(is_encrypted=False, pages=[page]))
    monkeypatch.setattr(ingest, "extract_pdf_pages", lambda *args, **kw: [page])
    items = ingest.parse_contract_pdf(tmp_path / "input.pdf")
    assert [x.page_content for x in items][:2] == ["第一条 总则", "第二条 付款"]
    assert items[-1].metadata["source_anchor"] == {"kind": "pdf_table", "table": 1, "row": 2}
    assert all(item.metadata["page"] == 7 for item in items)


def test_payment_daily_rate_does_not_silently_filter_by_penalty():
    from backend.app.contracts.query_plan import parse_comparison
    assert parse_comparison("比较付款条件，每日1%的预付款是否合适").terms.penalty is None


def test_lease_application_and_automatic_extension_are_distinct():
    source = "租期届满拟续租的，承租方应提前两个月提出书面申请。"
    auto = "服务期限届满，如双方均未书面提出异议，本协议自动延长一年。"
    lease, term = extract_structured([ContractChunk(id="l", text=source + auto, page=3)])["clauses"]
    assert lease["topic"] == "renewal" and lease.get("renewal_mode") is None
    assert lease["notice_period"] == 2 and lease["notice_unit"] == "month"
    assert lease["source"]["text"] == source
    assert term["topic"] == "renewal" and term["renewal_mode"] == "automatic"
    assert term["period"] == 1 and term["period_unit"] == "year"
    assert term["source"]["text"] == auto
    assert parse_comparison("哪些合同明确不自动续租？").terms.renewal_mode == "nonautomatic"
    assert parse_comparison("筛选包含自动续租条款的合同").terms.renewal_mode == "automatic"
    assert parse_comparison("租赁合同是否自动续租？").terms.renewal_mode is None
