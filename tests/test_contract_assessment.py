from collections import Counter
import hashlib

import pytest

from scripts.contract_assessment import Scorecard, distribution, edit_distance, grounded
from scripts.contract_mixed_corpus import GOLD, cases, payload
from scripts.contract_mixed_eval import cache_metrics
from test_contract_api import auth, create_record, workspace


def test_mixed_set_is_frozen_and_has_multiple_formats_versions_and_negatives():
    assert hashlib.sha256(payload()).hexdigest() == GOLD
    samples = list(cases())
    assert Counter(item["format"] for item in samples) == {"pdf": 48, "docx": 16, "scan": 8}
    assert len({item["number"] for item in samples}) == 64
    assert len({item["id"] for item in samples}) == 72
    assert sum(item["current"] for item in samples) == 64
    assert any(not gold for item in samples for gold in item["gold"].values())
    assert any(len(gold) > 1 for item in samples for gold in item["gold"].values())


def test_scorecard_wrong_position_missing_reference_and_multiple_installments():
    case = next(s for s in cases() if len(s["gold"]["payment"]) == 2)
    phrase = case["gold"]["payment"][0]
    ref = {"text": phrase["text"], "page": phrase["page"], "chunk_id": "s1"}
    assert grounded(case, ref)
    assert not grounded(case, {**ref, "page": 1})
    score = Scorecard()
    row = {"evidence": [ref], "status": "evidence", "version_id": "v1", "summary": ref}
    assert not score.retrieval(case, "payment", row, "v1")
    assert score.report()["answer_supported"]["ratio"] == 1
    assert score.report()["recall@4"]["ratio"] == 0.5
    assert not score.retrieval(case, "payment", row, "v2")
    assert score.report()["mrr"]["ratio"] == 0.5
    assert edit_distance("扫描合同", "扫猫合同") == 1
    assert distribution(range(1, 101))["p95_ms"] == 95
    assert cache_metrics('contract_cache_requests_total{kind="query",outcome="hit"} 2.0') == {"query/hit": 2}


def test_operational_metrics_do_not_include_identifiers(workspace):
    client = workspace.client
    record = create_record(workspace, "OBSERVE-24")
    client.get("/api/contracts/" + record, headers=auth())
    assert client.get("/health/dependencies").json() == {"status": "ready", "services": {"database": True}}
    result = client.get("/metrics").text
    assert "/api/contracts/{contract_id}" in result
    assert "contract_expired_leases" in result and "contract_oldest_wait_seconds" in result
    assert 'contract_dependency_up{service="database"} 1.0' in result
    assert record not in result and "OBSERVE-24" not in result


def test_telemetry_dependency_degraded_does_not_break_readiness(workspace):
    class MissingStore:
        client = None

        def check(self):
            raise RuntimeError("credential should never be exposed")

    client = workspace.client
    client.app.state.originals = MissingStore()
    try:
        assert client.get("/health/ready").status_code == 200
        r = client.get("/health/dependencies")
        assert r.status_code == 503 and r.json()["services"]["originals"] is False
        assert "credential" not in r.text
    finally:
        client.app.state.originals = None
