from prometheus_client import CollectorRegistry
from sqlalchemy import select
from test_contract_api import auth, create_record, make_pdf, run_job, upload, workspace

from backend.app.db.models import KnowledgeBaseUserGrant
from backend.app.retrieval.cache import TTL, ContractCache


class Memory:
    def __init__(self):
        self.values = {}
        self.expires = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex):
        self.values[key] = value
        self.expires[key] = ex

    def close(self):
        pass


def test_cache_binds_encrypted_value_to_scope_and_recovers_from_poisoning():
    store = Memory()
    cache = ContractCache(store, CollectorRegistry(), bytes(range(32)))
    for kind in TTL:
        cache.put(kind, ("reader-a", "付款"), ["17 days"])
        key = list(store.values)[-1]
        assert store.expires[key] == TTL[kind]
        assert cache.get(kind, ("reader-a", "付款")) == ["17 days"]
        assert cache.get(kind, ("reader-b", "付款")) is None
        assert all(s not in str(store.values) for s in ["reader-a", "付款", "17 days"])
        store.values[cache._key(kind, ("reader-b", "付款"))] = store.values[key]
        assert cache.get(kind, ("reader-b", "付款")) is None
        store.values[key] = "malformed"
        assert cache.get(kind, ("reader-a", "付款")) is None


def test_cache_version_change_and_immediate_revocation_override_cache_hits(workspace, monkeypatch):
    from backend.app.analysis import comparison
    record = create_record(workspace, "CACHE-1")
    first = upload(workspace, record, make_pdf("The buyer shall pay within 17 days."))
    assert run_job(workspace, first) == "succeeded"
    client = workspace.client
    saved = Memory()
    client.app.state.contract_cache = ContractCache(saved, CollectorRegistry(), bytes(range(32)))
    original = comparison.find_evidence
    lookups = []

    def record_reads(*args, **kwargs):
        lookups.append(kwargs["topic"])
        return original(*args, **kwargs)

    monkeypatch.setattr(comparison, "find_evidence", record_reads)

    def query(me="viewer", **extra):
        result = client.post("/api/contracts/compare", headers=auth(me),
                             json={"contract_ids": [record], "question": "比较付款条款和续约期限", **extra})
        assert result.status_code == 200, result.text
        return result.json()

    result = query()
    assert "17 days" in str(result) and len(lookups) == 2
    again = query()
    assert again["rows"] == result["rows"] and again["trace_id"] != result["trace_id"]
    assert lookups.count("payment") == 1
    assert "17 days" not in str(saved.values)
    assert "17 days" in str(query("editor")) and lookups.count("payment") == 2
    second = upload(workspace, record, make_pdf("The buyer shall pay within 23 days."))
    assert run_job(workspace, second) == "succeeded"
    current = query()
    assert "17 days" not in str(current) and "23 days" in str(current)
    assert "17 days" in str(query(version_id=first["id"]))
    with workspace.sessions.begin() as db:
        db.delete(db.scalar(select(KnowledgeBaseUserGrant).where(KnowledgeBaseUserGrant.user_id == workspace.viewer)))
    assert not query()["rows"]


def test_cache_unavailable_falls_back_to_database(workspace):
    class Offline(Memory):
        def get(self, key):
            raise ConnectionError("disconnected")
    record = create_record(workspace, "CACHE-2")
    first = upload(workspace, record, make_pdf("The buyer shall pay within 26 days."))
    assert run_job(workspace, first) == "succeeded"
    client = workspace.client
    client.app.state.contract_cache = ContractCache(Offline(), CollectorRegistry(), bytes(range(32)))
    response = client.post("/api/contracts/compare", headers=auth("viewer"), json={"question": "付款期限"})
    assert response.status_code == 200 and "26 days" in response.text
