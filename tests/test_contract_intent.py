import json
import httpx
import pytest
from pydantic import ValidationError

from backend.app.contracts.intent import TopicDecision
from backend.app.contracts.evidence import _clause_sentences
from backend.app.contracts.synthesis import QwenSynthesis
from test_contract_api import auth, create_record, make_pdf, run_job, upload, workspace


@pytest.fixture
def app_with_plan(workspace, tmp_path, monkeypatch):
    client = workspace.client
    secret = tmp_path / "lab-key"
    secret.write_text("fake-test-credential", encoding="ascii")
    engine = QwenSynthesis("https://testing.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", secret,
                           client.app.state.telemetry)
    client.app.state.synthesis = engine
    record = create_record(workspace, "PLAN-A")
    version = upload(workspace, record, make_pdf("The buyer shall pay within 18 days."))
    assert run_job(workspace, version) == "succeeded"
    calls = []
    reply = {"topics": ["payment"], "clarify": False}

    def respond(url, **kwargs):
        body = kwargs["json"]
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        name = body["response_format"]["json_schema"]["name"]
        calls.append(name)
        if name == "ContractTopics":
            assert body["max_tokens"] == 96
            assert body["messages"][1] == {"role": "user", "content": question[0]}
            assert len(body["messages"]) == 2
            if "error" in reply:
                raise httpx.ConnectError("simulated")
            result = reply
        else:
            result = {"quotes": {"S1": "The buyer shall pay within 18 days."}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
            "usage": {"total_tokens": 114},
        })

    question = [None]
    monkeypatch.setattr(httpx, "post", respond)

    def ask(q="付款条款是什么？", **extra):
        question[0] = q
        return client.post("/api/contracts/analyze", headers=auth("viewer"),
                           json={"question": q, "contract_ids": [str(record)], **extra})

    return ask, calls, reply


def test_independent_opt_ins_and_no_carryover(app_with_plan):
    ask, calls, reply = app_with_plan
    assert ask().json()["analysis"]["model"] == "off"
    assert ask(qwen_consent=True).status_code == 200 and not calls
    assert ask(qwen_plan_consent="true").status_code == 422 and not calls
    first = ask("这笔钱何时能给到？", qwen_plan_consent=True).json()
    assert first["analysis"]["steps"][0]["source"] == "qwen"
    assert first["analysis"]["model"] == "off" and calls == ["ContractTopics"]
    page = {"page_plan_id": first["trace_id"]}
    repeated = ask("这笔钱何时能给到？", **page)
    assert repeated.json()["analysis"]["steps"][0]["source"] == "previous_page"
    assert ask("这笔钱何时能给到？", offset=20, **page).status_code == 200
    assert ask("其他问题", **page).status_code == 409
    assert ask("这笔钱何时能给到？", party="新公司", **page).status_code == 409
    assert ask("这笔钱何时能给到？", qwen_plan_consent=True, **page).status_code == 422
    assert ask(previous_trace_id=first["trace_id"]).status_code == 200
    assert calls == ["ContractTopics"]
    assert ask(generate=True, qwen_consent=True).json()["analysis"]["model"] == "verified"
    assert calls == ["ContractTopics", "ContractQuotes"]
    assert ask(generate=True, qwen_consent=True, qwen_plan_consent=True).json()["analysis"]["model"] == "verified"
    assert calls[-2:] == ["ContractTopics", "ContractQuotes"] and len(calls) == 4
    reply["topics"] = ["breach", "payment"]
    r = ask("想看赔偿和打款要求", qwen_plan_consent=True)
    assert r.status_code == 200 and r.json()["scope"]["topics"] == ["breach", "payment"]


def test_strict_filters_and_invalid_scopes_do_not_call_model(app_with_plan):
    ask, calls, _ = app_with_plan
    for question in ["给我法律意见", "未来三工作日内到期的合同", "合同金额大于五十万元且合同金额小于一万元的付款方式"]:
        assert ask(question, qwen_plan_consent=True).status_code == 422
    assert ask("与甲方公司签订的合同付款期限", party="乙方公司", qwen_plan_consent=True).status_code == 422
    assert ask("付款期限至少30天", qwen_plan_consent=True).status_code == 200
    assert not calls


def test_fallback_never_exposes_unresolved_filters_or_overrides_sql(app_with_plan):
    ask, calls, reply = app_with_plan
    reply["sql"] = "ignored"
    r = ask("与金河公司签订的合同金额大于十万元的付款安排", qwen_plan_consent=True)
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 0 and data["analysis"]["steps"][0]["source"] == "rules_fallback"
    assert data["scope"]["party"] == "金河公司" and data["filters"]["minimum_amount"] == "100000"
    reply["error"] = True
    assert ask("能解释一下这件事情吗", qwen_plan_consent=True).status_code == 422
    assert ask("付款期限和违约责任", qwen_plan_consent=True).status_code == 422
    assert len(calls) == 3
    reply.clear()
    reply.update(topics=[], clarify=True)
    assert ask("这些规则呢？", qwen_plan_consent=True).status_code == 422
    reply.update(topics=[], clarify=False)
    assert ask("寄件地址在哪里", qwen_plan_consent=True).status_code == 422


@pytest.mark.parametrize("fields", [
    {"topics": ["payment", "payment"], "clarify": False},
    {"topics": ["breach"], "clarify": True}, {"topics": [], "clarify": 0},
    {"topics": ["sql"], "clarify": False}, {"topics": [], "clarify": False, "library_id": "other"},
    {"topics": ["renewal"]},
])
def test_untrusted_plan(fields):
    with pytest.raises(ValidationError):
        TopicDecision.model_validate(fields)


@pytest.mark.parametrize("topic,positive,negative", [
    ("payment", "被许可人应于每个授权年度开始前10日内缴清该年度的软件许可费。", "公司应于本月缴清保险费。"),
    ("breach", "因未妥善备份导致数据丢失的，服务方应赔偿恢复数据产生的实际损失。", "项目负责人负责核算损失。"),
    ("renewal", "受托经纪人应在到期前向委托方发出书面续签邀请。", "保险到期应发出续签邀请。"),
    ("termination", "任一方均可无理由提前3日书面通知对方解除合同。", "管理员可在三日内解除账号冻结。"),
    ("termination", "承租人擅自转租的，出租人可在发现后10日内解除租赁合同。", "本合同没有约定提前终止权。"),
])
def test_candidate_is_operational_and_verbatim(topic, positive, negative):
    assert _clause_sentences(positive, topic) == [positive]
    assert _clause_sentences(negative, topic) == []
    assert _clause_sentences("仅供参考：" + positive, topic) == []
