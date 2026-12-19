"""Use the actual DocPilot request builders with no network or production credentials."""
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import requests
from prometheus_client import CollectorRegistry, generate_latest

from backend.app.analysis.synthesis import configured_synthesis, synthesize
from backend.app.core.config import rerank_options
from backend.app.core.environment import model_api_key
from backend.app.observability.model_usage import usage_context
from backend.app.observability.telemetry import MeasuredReranker, Telemetry
from backend.app.retrieval.vectors import ContractVectors

BASE = "https://ws-synthetic.cn-beijing.maas.aliyuncs.com"
QUESTION = "合成合同中，甲方应在验收后多少日内付款？"
CLAUSES = ["双方应当对测试项目资料保密三年。", "甲方应于验收合格后十七日内支付全部合同款。"]
DUMMY = "synthetic-key-for-tests"


def synthetic_requests(folder):
    """Return only synthetic request bodies for an independently authorized host check."""
    key = Path(folder) / "fixture.key"
    key.write_text(DUMMY, encoding="ascii")
    settings = dict(
        CONTRACT_EMBEDDING_API_KEY_FILE=str(key), CONTRACT_RERANK_API_KEY_FILE=str(key),
        CONTRACT_QWEN_API_KEY_FILE=str(key), CONTRACT_ANALYSIS_PROVIDER="qwen",
        CONTRACT_QWEN_BASE_URL=BASE + "/compatible-mode/v1",
        CONTRACT_EMBEDDING_BASE_URL=BASE + "/compatible-mode/v1",
        CONTRACT_EMBEDDING_MODEL="text-embedding-v4", CONTRACT_VECTOR_MODE="milvus",
        CONTRACT_MILVUS_COLLECTION="docpilot_fixture", CONTRACT_MILVUS_URI="http://contract-milvus:19530",
        CONTRACT_RERANK_URL=BASE + "/compatible-api/v1/reranks", CONTRACT_RERANK_MODEL="qwen3-rerank",
    )
    payloads = {}

    def save(stage, payload):
        assert stage not in payloads and DUMMY not in json.dumps(payload)
        payloads[stage] = payload

    def chat(url, **kwargs):
        assert url == BASE + "/compatible-mode/v1/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer " + DUMMY
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        body = kwargs["json"]
        plan = body["response_format"]["json_schema"]["name"] == "ContractTopics"
        save("plan" if plan else "selection", body)
        output = {"topics": ["payment"], "clarify": False} if plan else {"quotes": {"S1": CLAUSES[1]}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "usage": {"total_tokens": 22},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}],
        })

    def embeddings(client, request, **kwargs):
        assert str(request.url) == BASE + "/compatible-mode/v1/embeddings"
        assert request.headers["authorization"] == "Bearer " + DUMMY
        assert not client.follow_redirects and not client.trust_env
        body = json.loads(request.content)
        assert body["dimensions"] == 1024 and body["encoding_format"] == "float"
        save("embedding", body)
        rows = [{"object": "embedding", "index": i, "embedding": [0.25] * 1024} for i in range(3)]
        return httpx.Response(200, request=request, json={"object": "list", "model": body["model"],
                                                          "data": rows, "usage": {"total_tokens": 31}})

    def rank(session, url, **kwargs):
        assert url == settings["CONTRACT_RERANK_URL"]
        assert not kwargs["allow_redirects"] and not session.trust_env
        assert kwargs["headers"]["Authorization"] == "Bearer " + DUMMY
        save("rerank", kwargs["json"])
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({"results": [{"index": 1, "relevance_score": 0.9}],
                                     "usage": {"total_tokens": 18}}).encode()
        return reply

    with patch.dict("os.environ", settings, clear=True), patch.object(httpx, "post", chat), \
            patch.object(httpx.Client, "send", embeddings), patch.object(requests.Session, "post", rank), \
            usage_context(scope=None) as account:
        registry = CollectorRegistry()
        engine = configured_synthesis(Telemetry(registry))
        assert engine.classify(QUESTION, 10).topics == ["payment"]
        vectors = ContractVectors.from_environment()
        # One test batch includes both the question and the two synthetic clauses.
        assert len(vectors.embeddings.embed_documents([QUESTION, *CLAUSES])) == 3
        reranker = MeasuredReranker(**rerank_options())
        result = reranker.rerank(query=QUESTION, documents=CLAUSES, top_n=2)
        evidence = [dict(citation=1, role="clause", text=CLAUSES[result[0].index], topic="payment")]
        assert synthesize(engine, QUESTION, evidence, 10)[0] == "consent_required"
        assert "selection" not in payloads
        assert synthesize(engine, QUESTION, evidence, 10, qwen_consent=True)[0] == "verified"
        assert [(e["stage"], e["total_tokens"]) for e in account.events] == [
            ("query_planning", 22), ("document_embedding", 31), ("rerank", 18), ("context_selection", 22)]
        assert all(e["details"]["duration_ms"] >= 0 for e in account.events)
        raw = generate_latest(registry).decode()
        for model in ("qwen3.7-flash", "text-embedding-v4", "qwen3-rerank"):
            for name in ("enterprise_model_calls_total", "enterprise_model_tokens_total",
                         "enterprise_model_call_seconds_count"):
                assert any(line.startswith(name + "{") and 'model="' + model + '"' in line
                           for line in raw.splitlines())
        assert all(value not in raw for value in [DUMMY, QUESTION, *CLAUSES])
    return payloads


def test_synthetic_bailian_roundtrip(tmp_path):
    assert list(synthetic_requests(tmp_path)) == ["plan", "embedding", "rerank", "selection"]


@pytest.mark.parametrize("invalid", ["", "short", "first-line-of-key\nsecond-line-of-key"])
def test_file_key_fails_closed_without_env_fallback(tmp_path, monkeypatch, invalid):
    path = tmp_path / "model.key"
    path.write_text(invalid, encoding="ascii")
    name = "CONTRACT_EMBEDDING_API_KEY"
    monkeypatch.setenv(name + "_FILE", str(path))
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError):
        model_api_key(name)
    path.write_text(DUMMY, encoding="ascii")
    monkeypatch.setenv(name, "must-not-fall-back")
    with pytest.raises(RuntimeError):
        model_api_key(name)
