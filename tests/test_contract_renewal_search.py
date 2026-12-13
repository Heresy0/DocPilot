import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.contracts.evidence import GroundedPaymentSummary, RankedPaymentSummary, clause_excerpt, payment_excerpt
from backend.app.contracts.models import ContractChunk
from backend.app.contracts.search import _has_renewal_clause, find_evidence, is_payment_question, is_renewal_question
from backend.app.knowledge.retrieval.reranker import RerankResult


@pytest.mark.parametrize("text", [
    "无异议时，本合同自动续约一年。",
    "本合同到期不续签。",
    "本协议自动续期六个月。",
    "经双方书面同意后，合同续期六个月。",
    "本合同自动续期一年，乙方需办理保险续期。",
    "一方拟不续约，须在期限届满前45日书面通知对方。",
    "续订须经双方书面同意。",
    "续约前30日通知另一方。",
    "合同到期后自动顺延一年。",
    "本合同的有效期经双方书面同意后延长六个月。",
    "本合同期满后若有意继续合作，双方须另行签署协议。",
    "本协议可展期六个月。",
    "本合同未约定续约条件，但附件明确双方书面同意后方可续签。",
    "The agreement shall automatically renew for another year.",
    "The agreement may be extended for twelve months subject to mutual consent.",
])
def test_renewal_keeps_operative_terms_and_negative_decisions(text):
    assert _has_renewal_clause(text)
    assert clause_excerpt([{"chunk_id": "authorized", "text": text}], topic="renewal") == {
        "chunk_id": "authorized", "text": text,
    }


@pytest.mark.parametrize("text", [
    "本合同未明确是否自动续签。",
    "本合同未约定自动续约。",
    "双方没有单独的续约条款。",
    "本合同没有单独的自动续约条款。",
    "双方未就自动续期达成一致。",
    "本合同约定承运人保单自动续期六个月。",
    "下季度设备质保期可自动续期。",
    "本合同履行期间乙方须续期营业许可证。",
    "Each certificate renewal requires written notice.",
    "The insurance policy will automatically renew for one year.",
    "续约事项尚未约定。",
    "收取费用不代表自动续约。",
    "续约申请手续费由乙方承担。",
    "续约费率按新标准执行。",
    "双方可要求交货展期三日。",
    "合同期满后仍继续履行保密义务。",
    "本合同到期后如有未交货物，交付期顺延三天。",
    "本合同明年六月到期。",
    "甲方自收到发票后30日内付清全部合同价款。",
    "No automatic renewal clause exists.",
    "The agreement will extend the delivery period by a week.",
])
def test_renewal_ignores_missing_terms_and_unrelated_extensions(text):
    assert not _has_renewal_clause(text)
    assert clause_excerpt([{"chunk_id": "unrelated", "text": text}], topic="renewal") is None


def test_question_topics_and_payment_excerpt_remain_distinct():
    assert is_renewal_question("合同到期后能否顺延？")
    assert is_renewal_question("合同展期怎么申请？")
    assert is_renewal_question("续订应提前多久通知？")
    assert is_renewal_question("是否自动续签？")
    assert not is_renewal_question("合同何时到期？")
    assert not is_renewal_question("付款期限能否顺延？")
    assert not is_renewal_question("许可证续期是否影响付款？")
    assert not is_payment_question("这份合同是否自动续约？")
    assert is_payment_question("合同到期后何时付款？")

    sentence = "甲方应于发票送达后的第三十日结清全部价款。"
    evidence = [{"chunk_id": "pay", "text": "本合同不续签。\n" + sentence}]
    assert payment_excerpt(evidence) == clause_excerpt(evidence) == {"chunk_id": "pay", "text": sentence}


def test_retriever_applies_the_requested_topic_before_ranking():
    version = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), knowledge_base_id=uuid4(), state="ready")
    chunks = [
        ContractChunk(id="payment", page=1, text="甲方应在发票送达后30日内付款。"),
        ContractChunk(id="renewal", page=2, text="甲乙双方书面同意后可续订一年。"),
        ContractChunk(id="absent", page=3, text="本附件未约定续约事项。"),
    ]
    session = SimpleNamespace(scalars=lambda statement: SimpleNamespace(all=lambda: chunks))
    assert find_evidence(session, version, "怎么续约？", topic="renewal") == [
        {"chunk_id": "renewal", "text": chunks[1].text, "page": 2},
    ]
    assert find_evidence(session, version, "怎么付款？") == [
        {"chunk_id": "payment", "text": chunks[0].text, "page": 1},
    ]


def test_renewal_summary_models_can_select_only_verbatim_renewal_sentences():
    contract = uuid4()
    quote = "本协议期满后自动续签一年。"
    notice = "有意不续约的一方须提前60日书面通知另一方。"
    payment = "甲方应在收到发票后30日内付款。"
    rows = [{"contract_id": contract, "evidence": [{"chunk_id": "source", "text": quote + notice + payment}]}]

    def rerank(*, query, documents, top_n):
        assert query == "不续约的通知要求是什么？" and top_n == 1
        assert documents == [quote, notice]
        return [RerankResult(index=1, relevance_score=0.7)]

    def create(**kwargs):
        assert "续约条款" in kwargs["messages"][0]["content"]
        claims = {"excerpts": [{"chunk_id": "source", "text": entry} for entry in (
            payment, "本协议期满后自动续签两年。", notice,
        )]}
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(claims, ensure_ascii=False)),
        )])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    for model in (RankedPaymentSummary(SimpleNamespace(rerank=rerank)), GroundedPaymentSummary(client, "fixture")):
        assert model.select("不续约的通知要求是什么？", rows, topic="renewal") == {
            contract: {"chunk_id": "source", "text": notice},
        }
