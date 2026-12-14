import json

import httpx
import pytest

from backend.app.contracts.synthesis import QwenSynthesis, configured_synthesis, synthesize
from test_contract_api import auth, create_record, make_pdf, run_job, upload, workspace


ORIGIN = "https://sample.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
TEXT = "The buyer shall pay within 17 days."


@pytest.fixture
def qwen(monkeypatch, tmp_path):
    secret = tmp_path / "test"
    secret.write_text("synthetic-test-only", encoding="ascii")
    monkeypatch.setenv("CONTRACT_ANALYSIS_PROVIDER", "qwen")
    monkeypatch.setenv("CONTRACT_QWEN_API_KEY_FILE", str(secret))
    monkeypatch.setenv("CONTRACT_QWEN_BASE_URL", ORIGIN)
    return configured_synthesis(None)


def success(url, content, finish="stop"):
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "usage": {"total_tokens": 123},
    })


def test_qwen_requires_separate_consent_on_every_submission(workspace, qwen, monkeypatch):
    client = workspace.client
    record = create_record(workspace, "APPROVAL-1")
    version = upload(workspace, record, make_pdf(TEXT))
    assert run_job(workspace, version) == "succeeded"
    qwen.telemetry = client.app.state.telemetry
    client.app.state.synthesis = qwen
    calls = []

    def stub(url, **kwargs):
        calls.append(url)
        assert url == ORIGIN + "/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer synthetic-test-only"
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        req = kwargs["json"]
        assert req["model"] == "qwen3.7-flash" and req["enable_thinking"] is False
        assert req["response_format"]["json_schema"]["strict"]
        data = json.loads(req["messages"][1]["content"])
        assert set(data) == {"question", "sources"}
        assert data["sources"] == [{"citation": 1, "sentences": [TEXT]}]
        return success(url, json.dumps({"quotes": {"S1": TEXT}}))

    monkeypatch.setattr(httpx, "post", stub)
    config = client.get("/ui/config")
    assert config.headers["cache-control"] == "no-store"
    assert config.json()["workspaces"] == []
    assert config.json()["analysis_provider"] == "qwen" and ORIGIN not in config.text
    assert "synthetic-test-only" not in config.text
    client.get("/health/dependencies")

    def ask(**options):
        r = client.post("/api/contracts/analyze", headers=auth(), json={"question": "付款期限", **options})
        assert r.status_code == 200
        return r.json()

    assert ask()["analysis"]["model"] == "off"
    assert ask(qwen_consent=True)["analysis"]["model"] == "off"
    assert ask(generate=True)["analysis"]["model"] == "consent_required"
    assert ask(generate=True, qwen_consent=False)["analysis"]["model"] == "consent_required"
    for bad in (1, "true", "false", None):
        assert client.post("/api/contracts/analyze", headers=auth(), json={
            "question": "付款期限", "generate": True, "qwen_consent": bad}).status_code == 422
    assert not calls
    result = ask(generate=True, qwen_consent=True)
    assert result["analysis"]["model"] == "verified" and result["analysis"]["lines"][0]["sentence"] == TEXT
    assert ask(generate=True, previous_trace_id=result["trace_id"])["analysis"]["model"] == "consent_required"
    assert ask(generate=True)["analysis"]["model"] == "consent_required"
    assert len(calls) == 1
    assert qwen.telemetry.qwen_tokens._value.get() == 123
    assert qwen.telemetry.qwen_requests._value.get() == qwen.telemetry.qwen_reported._value.get() == 1


@pytest.mark.parametrize("mode", ["length", "http", "redirect", "timeout", "wrong", "extra", "duplicate", "incomplete"])
def test_qwen_failure_never_retries_or_returns_unchecked_lines(qwen, monkeypatch, mode):
    calls = []

    def reply(url, **kwargs):
        calls.append(1)
        if mode == "timeout":
            raise httpx.ReadTimeout("timed out")
        if mode in {"http", "redirect"}:
            return httpx.Response(429 if mode == "http" else 307, request=httpx.Request("POST", url))
        quote = json.dumps({"S1": TEXT})
        content = '{"quotes":' + quote + '}'
        if mode == "wrong":
            content = content.replace("17", "71")
        if mode == "extra":
            content = '{"more":true,"quotes":' + quote + '}'
        if mode == "duplicate":
            content = '{"quotes":{},"quotes":' + quote + '}'
        if mode == "incomplete":
            content = '{"quotes":{}}'
        return success(url, content, "length" if mode == "length" else "stop")

    monkeypatch.setattr(httpx, "post", reply)
    evidence = [{"citation": 1, "text": TEXT, "topic": "payment", "role": "clause"}]
    assert synthesize(qwen, "付款期限", evidence, 20, qwen_consent=True) == ("rejected", [], [])
    assert len(calls) == 1


def test_qwen_explicit_target_and_provider_only(qwen, monkeypatch):
    for bad in [ORIGIN + "/", ORIGIN + "?url=https://example.com", ORIGIN.replace("https:", "http:"),
                ORIGIN.replace("maas.", "maas.test."), ORIGIN.replace("sample", "user@sample")]:
        with pytest.raises(ValueError):
            QwenSynthesis(bad, "unused")
    monkeypatch.setenv("CONTRACT_ANALYSIS_PROVIDER", "unknown")
    with pytest.raises(ValueError):
        configured_synthesis(None)
    monkeypatch.setenv("CONTRACT_ANALYSIS_PROVIDER", "local")
    monkeypatch.setenv("CONTRACT_LOCAL_ANALYSIS_URL", "http://localhost:11434")
    assert configured_synthesis(None).provider == "local"
