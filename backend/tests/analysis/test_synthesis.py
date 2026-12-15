import pytest

from backend.app.analysis.synthesis import LocalSynthesis, synthesize, verified_contrasts, verified_lines


def sample():
    return {"lines": [{"citation": 1, "sentence": "收到发票后30日内支付。"},
                      {"citation": 2, "sentence": "验收合格后45日内支付。"}],
            "comparisons": [{"left": 3, "right": 4, "relation": "shorter"}]}


def terms():
    return {3: {"period": 30, "unit": "day", "stage": None, "contract": 1},
            4: {"period": 45, "unit": "day", "stage": None, "contract": 2}}


def test_analysis_recomputes_numbers_preserves_units_and_requires_each_original():
    draft = sample()
    reviewed = terms()
    result, = verified_contrasts(draft, reviewed)
    assert result["citations"] == [3, 4] and "前者短 15 日" in result["text"]
    for update in ({"contract": 1}, {"unit": "business_day"}, {"period": 15}, {"stage": "尾款"}):
        with pytest.raises(ValueError):
            verified_contrasts(draft, {**reviewed, 4: reviewed[4] | update})
    choices = {line["citation"]: [line["sentence"]] for line in draft["lines"]}
    assert verified_lines(draft, choices) == draft["lines"]
    for altered in ([draft["lines"][0]], [draft["lines"][0]]*2,
                    [{"citation": 1, "sentence": draft["lines"][1]["sentence"]}, draft["lines"][1]]):
        with pytest.raises(ValueError):
            verified_lines({"lines": altered}, choices)
    assert synthesize(None, "", [], 0) == ("unconfigured", [], [])


@pytest.mark.parametrize("url", ["https://example.org", "http://user@127.0.0.1:11434",
                                 "http://localhost.example.com:11434", "http://127.0.0.1:11434/redirect"])
def test_analysis_local_model_has_no_external_endpoint(url):
    with pytest.raises(ValueError):
        LocalSynthesis(url, "deepseek-r1:latest")
    with pytest.raises(ValueError):
        LocalSynthesis("http://localhost:11434", "large:cloud")


def test_analysis_model_selects_verified_comparisons_only(monkeypatch):
    import json

    import httpx
    draft = sample()
    choices = {line["citation"]: [line["sentence"]] for line in draft["lines"]}
    def reply(url, **kwargs):
        assert not kwargs["trust_env"]
        data = kwargs["json"]
        schema = data["format"]["properties"]
        assert schema["quotes"]["required"] == ["S1", "S2"]
        assert schema["comparisons"]["items"]["enum"] == ["P1"]
        values = json.loads(data["messages"][1]["content"])
        assert values["candidates"] == {"P1": {"left": 3, "right": 4, "relation": "shorter"}}
        result = {"quotes": {f"S{i}": v[0] for i, v in choices.items()}, "comparisons": ["P1"]}
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"done": True, "message": {"content": json.dumps(result)}})

    monkeypatch.setattr(httpx, "post", reply)
    engine = LocalSynthesis("http://127.0.0.1:11434", "deepseek-r1:latest")
    assert engine.draft("比较付款", choices, 12, terms=terms()) == draft
