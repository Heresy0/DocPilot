import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.contracts.evidence import GroundedPaymentSummary, RankedPaymentSummary, clause_excerpt
from backend.app.contracts.models import ContractChunk
from backend.app.contracts.search import find_evidence, is_breach_question, is_termination_question
from backend.app.knowledge.retrieval.reranker import RerankResult
from scripts.contract_clause_holdout import generate_corpus


@pytest.mark.parametrize(("question", "termination", "breach"), [
    ("发生根本违约时能否解除合同？", True, False),
    ("如果解除合同，要提前几天通知？", True, False),
    ("违约责任和解除条件分别是什么？", True, True),
    ("逾期付款的违约金如何计算？", False, True),
    ("若主合同没有终止通知，何时算根本违约？", True, True),
    ("合同到期日期是什么？", False, False),
    ("如何解除账户冻结？", False, False),
    ("何时可以终止保修？", False, False),
    ("自动续约多久？", False, False),
])
def test_question_topics_resolve_contract_scope_and_related_context(question, termination, breach):
    assert is_termination_question(question) is termination
    assert is_breach_question(question) is breach


@pytest.mark.parametrize(("topic", "operative", "unrelated"), [
    ("termination", "本合同未另外规定解除方式，但双方仍可以签署书面协议解除本合同。", "担保人可以解除质押。"),
    ("termination", "供应方不得提前解约。", "甲方按月结清上月费用。"),
    ("termination", "合同终止后，承包方应向甲方移交全部竣工资料。", "质保期可提前终止。"),
    ("breach", "任何一方都不承担间接损失的赔偿责任。", "本合同于三年后终止。"),
    ("breach", "双方未约定违约金，但供货方逾期交货的，应赔偿仓储损失。", "费用登记示例属于样张。"),
    ("breach", "未按期交货的一方应在收到索赔通知后五日内赔偿买方的实际损失。", "承包方可提前解约。"),
])
def test_retrieval_and_excerpt_keep_the_complete_operative_sentence(topic, operative, unrelated):
    version = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), knowledge_base_id=uuid4(), state="ready")
    text = f"章节说明。\n{operative}\n其他事项。"
    chunks = [ContractChunk(id="unrelated", page=1, text=unrelated),
              ContractChunk(id="operative", page=2, text=text)]
    session = SimpleNamespace(scalars=lambda statement: SimpleNamespace(all=lambda: chunks))
    evidence = find_evidence(session, version, "合同条款如何规定？", topic=topic)
    assert evidence == [{"chunk_id": "operative", "text": text, "page": 2}]
    assert clause_excerpt(evidence, topic=topic) == {"chunk_id": "operative", "text": operative}


@pytest.mark.parametrize(("topic", "label", "quote", "other_topic"), [
    ("termination", "解除条款", "任一方须提前三十日书面通知方可解除本合同。", "逾期交货的，供应商应赔偿仓储费用。"),
    ("breach", "违约责任条款", "逾期供货的，供应商按日支付违约金。", "任一方须提前四十五日书面通知方可解除本合同。"),
])
def test_models_only_select_complete_visible_clauses_from_authorized_chunks(topic, label, quote, other_topic):
    contract = uuid4()
    partially_visible = quote[:-1] + "，并应按次日送达时间起算。"
    text = f"{other_topic}{quote}".ljust(698 - len(quote), "\n") + partially_visible
    assert len(text) > 700
    rows = [{"contract_id": contract, "evidence": [{"chunk_id": "authorized", "text": text}]}]

    def rerank(*, query, documents, top_n):
        assert query == label and top_n == 1
        assert documents == [quote]
        return [RerankResult(index=0, relevance_score=0.8)]

    def create(**kwargs):
        system, payload = kwargs["messages"]
        assert label in system["content"]
        assert json.loads(payload["content"])["evidence"][0]["text"] == text[:700]
        claims = {"excerpts": [{"chunk_id": key, "text": entry} for key, entry in (
            ("fake-id", quote), ("authorized", other_topic), ("authorized", quote[1:]),
            ("authorized", text[698 - len(quote):700]), ("authorized", quote),
        )]}
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(claims, ensure_ascii=False)),
        )])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    for model in (RankedPaymentSummary(SimpleNamespace(rerank=rerank)), GroundedPaymentSummary(client, "fixture")):
        assert model.select(label, rows, topic=topic) == {contract: {"chunk_id": "authorized", "text": quote}}


@pytest.mark.parametrize("topic", ["termination", "breach"])
def test_holdout_manifest_and_gold_match_frozen_hashes(tmp_path, topic):
    manifest, gold = generate_corpus(tmp_path, topic)
    assert len(manifest) == 13
    assert len(gold["questions"]) == 14
    assert {item["scope"] for item in manifest} == {"public", "restricted", "foreign"}
