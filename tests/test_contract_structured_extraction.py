import json

import pytest

from backend.app.contracts.models import ContractChunk
from backend.app.contracts.structured import EXTRACTION_VERSION, extract_structured


def _chunk(chunk_id, text, *, page=None, kind=None, anchor=None):
    return ContractChunk(id=chunk_id, text=text, page=page, source_kind=kind, source_anchor=anchor)


def test_candidates_preserve_original_sources_and_cross_format_locations():
    a = _chunk("pdf", "甲方（采购方）：广州山茶科技有限公司\n签署日期：２０２５年２月２８日\n合同金额：人民币１２.５万元。",
               page=2, kind="pdf_text")
    anchor = {"kind": "table_row", "table": 2, "row": 3, "section": ["合同信息"]}
    b = _chunk("docx", "乙方 | 云杉设备有限公司 | 到期日 | 2026-8-3", kind="docx", anchor=anchor)
    out = extract_structured([a, b])
    assert out["schema_version"] == EXTRACTION_VERSION
    assert {field: items[0]["value"] for field, items in out["fields"].items()} == {
        "party_a": "广州山茶科技有限公司", "party_b": "云杉设备有限公司", "amount": "125000.00",
        "currency": "CNY", "signed_on": "2025-02-28", "expires_on": "2026-08-03",
    }
    assert out["fields"]["amount"][0]["source"] == {
        "chunk_id": "pdf", "page": 2, "source_kind": "pdf_text", "source_anchor": None,
        "text": "合同金额：人民币１２.５万元。",
    }
    assert out["fields"]["party_b"][0]["source"] == {
        "chunk_id": "docx", "page": None, "source_kind": "docx", "source_anchor": anchor,
        "text": "乙方 | 云杉设备有限公司",
    }
    assert json.loads(json.dumps(out)) == out


def test_invalid_field_values_are_omitted_and_conflicting_amounts_remain_candidates():
    raw = _chunk("page-1", "甲方：____\n签署日期：2025-02-29\n到期日期：2025-8月1\n币种：等待确认\n合同金额：¥500")
    first = _chunk("page-2", "合同金额：2000元。", page=2)
    second = _chunk("page-3", "合同总额：USD 1,250.50", page=3)
    out = extract_structured([raw, first, second, first])
    assert set(out["fields"]) == {"amount", "currency"}
    assert [item["value"] for item in out["fields"]["amount"]] == ["2000.00", "1250.50"]
    assert [item["value"] for item in out["fields"]["currency"]] == ["USD"]
    assert len({item["id"] for item in out["fields"]["amount"]}) == 2
    assert out == extract_structured([raw, first, second])


def test_english_labeled_fields_are_time_and_number_candidates():
    raw = _chunk("en", "PARTY A: Green Tea Ltd.\nContract Amount: EUR 850.50\nSigned on: 2025/10/30")
    out = extract_structured([raw])
    assert {field: items[0]["value"] for field, items in out["fields"].items()} == {
        "party_a": "Green Tea Ltd.", "amount": "850.50", "currency": "EUR", "signed_on": "2025-10-30",
    }


def test_payment_and_breach_take_distinct_exact_sources():
    payment = "甲方应在收到发票后三十个工作日内向乙方支付合同款。"
    breach = "乙方逾期交货的，乙方应在收到通知后10日内赔偿甲方损失。"
    anchor = {"kind": "paragraph", "paragraph": 3, "section": ["违约"]}
    inputs = [_chunk("pay", payment, page=4), _chunk("breach", breach, kind="docx", anchor=anchor)]
    pay, default = extract_structured(inputs)["clauses"]
    assert {key: pay[key] for key in ("topic", "subject", "action", "condition", "period", "period_unit")} == {
        "topic": "payment", "subject": "甲方", "action": "支付", "condition": "在收到发票后",
        "period": 30, "period_unit": "business_day",
    }
    assert {key: default[key] for key in ("topic", "subject", "action", "condition", "period", "period_unit")} == {
        "topic": "breach", "subject": "乙方", "action": "赔偿", "condition": "乙方逾期交货的",
        "period": 10, "period_unit": "day",
    }
    assert pay["source"]["text"] == payment
    assert default["source"]["text"] == breach
    assert default["source"]["source_anchor"] == anchor


def test_unrelated_risk_or_example_is_not_structured_as_an_obligation():
    excerpts = [
        "预算建议于收到发票后20日内支付合同款。",
        "付款期限：验收后20日内，仅供参考。",
        "甲方应于收到发票后20日内支付货款的内容仅供参考。",
        "本合同未约定付款期限。",
        "双方未约定违约责任。",
        "付款期限：暂无约定。",
    ]
    out = extract_structured([_chunk("examples", "\n".join(excerpts))])
    assert out["clauses"] == []
    quotes = ["甲方逾期付款的，甲方应支付双方约定的违约金。", "任何一方都不承担间接损失的赔偿责任。"]
    out = extract_structured([_chunk("risk", "\n".join(quotes), page=5)])
    assert [clause["topic"] for clause in out["clauses"]] == ["breach", "breach"]
    assert out["clauses"][0]["period"] is None
    assert out["clauses"][1]["action"] == "不承担间接损失的赔偿责任"
    assert out["clauses"][1]["subject"] == "任何一方"
    assert [clause["source"]["text"] for clause in out["clauses"]] == quotes


@pytest.mark.parametrize(("quote", "period", "unit"), [
    ("付款期限：发票送达后十二个工作日内。", 12, "business_day"),
    ("甲方应于验收完成后第一期在一百零二日内支付款项。", 102, "day"),
    ("乙方应于收到通知后一百二日内支付货款。", None, None),
    ("甲方应于2026年6月30日内支付款项。", None, None),
    ("The buyer shall pay within 28 business days after receipt of the invoice.", 28, "business_day"),
    ("甲方应于验收完毕后٣٠日内支付款项。", 30, "day"),
    ("甲方应在收到发票后10日内或验收后15日内支付款项。", None, None),
])
def test_periods_use_the_actual_qualified_span_and_handle_ambiguity(quote, period, unit):
    candidate, = extract_structured([_chunk("pay", quote, page=1)])["clauses"]
    assert (candidate["period"], candidate["period_unit"]) == (period, unit)
    assert candidate["source"]["text"] == quote


def test_english_breach_condition_and_penalty_are_unchanged_in_source():
    quote = "If delivery is late, the supplier shall pay an agreed penalty within 5 days."
    candidate, = extract_structured([_chunk("en", quote, page=1)])["clauses"]
    assert (candidate["topic"], candidate["subject"], candidate["action"], candidate["condition"]) == (
        "breach", "the supplier", "pay an agreed penalty", "If delivery is late",
    )
    assert (candidate["period"], candidate["period_unit"], candidate["source"]["text"]) == (5, "day", quote)


@pytest.mark.parametrize("quote", [
    "乙方在30日内未交货的情况下应赔偿甲方损失。",
    "乙方逾期交货时应赔偿30日内造成的全部损失。",
])
def test_default_trigger_or_loss_window_is_not_a_remedy_deadline(quote):
    candidate, = extract_structured([_chunk("breach", quote, page=1)])["clauses"]
    assert candidate["topic"] == "breach"
    assert candidate["period"] is None and candidate["period_unit"] is None
    assert candidate["source"]["text"] == quote


@pytest.mark.parametrize(("topic", "operative", "excluded"), [
    ("payment", "收到发票后四个工作日内，买方须汇付全部尾款。", "甲方逾期支付货款，须每日支付五十元违约金。"),
    ("payment", "甲方在货物交付后五日内向卖方支付货款，并另行承担违约金。", "迟延返还的每日支付三十元罚息。"),
    ("breach", "违反数据使用限制的一方必须赔偿直接损失。", "此处示意文字不构成违约责任约定。"),
    ("breach", "A breaching party must compensate the owner.", "A draft for illustration only."),
    ("termination", "甲方可通过书面通知立即终止本协议。", "甲方可通过书面通知暂停服务。"),
    ("termination", "乙方须提前十二个工作日向对方发出书面通知解除合同。", "提前两天发出提醒。"),
    ("renewal", "双方可在履约期满前二十日协商续订合同。", "续订安排仍为内部草稿。"),
    ("renewal", "有效期到期后自动顺延三个月。", "保修有效期到期后自动顺延三个月。"),
])
def test_terms_require_an_operative_action_and_scoped_obligation(topic, operative, excluded):
    from backend.app.contracts.search import _CLAUSE_MATCHERS
    assert _CLAUSE_MATCHERS[topic](operative)
    assert not _CLAUSE_MATCHERS[topic](excluded)
    result = extract_structured([_chunk("pair", operative + "\n" + excluded, page=3)])
    assert [row["source"]["text"] for row in result["clauses"] if row["topic"] == topic] == [operative]


def test_renewal_excerpt_keeps_consecutive_decision_and_procedure_only():
    from backend.app.contracts.evidence import clause_excerpt
    quote = "本协议到期不自动续签。续签必须提前三十日书面通知对方。"
    ref = {"chunk_id": "x", "text": "签收确认。"+quote+"对方应及时交货。"}
    assert clause_excerpt([ref], topic="renewal")["text"] == quote
    terms = extract_structured([_chunk("x", "双方签章后八个自然日内，买方应汇付服务费用。")])
    assert terms["clauses"][0]["period"] == 8 and terms["clauses"][0]["period_unit"] == "calendar_day"
