"""A typed vector outage stops primary retrieval, but not safe optional fallback."""
import pytest

from test_evidence_coordinator import setup as agent_setup, collect
from test_evidence_feedback import setup as feedback_setup, execute as feedback, outcome
from backend.app.knowledge.retrieval.milvus_store import VectorStoreUnavailable
from backend.app.documents.shared_manufacturing_library import SharedLibraryChanged
from backend.app.security.authorization import AuthorizationDenied

PRIVATE = "synthetic-vector-private-response"


@pytest.mark.parametrize("change", [None, "revoke", "source"])
def test_agent_vector_outage_rechecks_access_and_sources_before_fallback(change):
    scope, retrieval, guard, _, coordinator = agent_setup(actions=[
        dict(action="search", reason="missing_evidence", query="补查工艺温度")])
    original = retrieval.search
    def search(query, **kwargs):
        if retrieval.searches:
            if change == "revoke": guard.allowed = False
            raise VectorStoreUnavailable(PRIVATE)
        return original(query, **kwargs)
    retrieval.search = search
    refresh = retrieval.refresh_evidence
    def current(*a, **kw):
        if change == "source" and len(retrieval.searches) and len(coordinator.decider.calls):
            raise SharedLibraryChanged("rule withdrawn")
        return refresh(*a, **kw)
    retrieval.refresh_evidence = current
    if change:
        with pytest.raises(AuthorizationDenied if change == "revoke" else SharedLibraryChanged):
            collect(scope, coordinator)
    else:
        result, trace = collect(scope, coordinator)
        assert [(doc.id, doc.page_content) for doc in result.documents] == [
            (doc.id, doc.page_content) for doc in retrieval.initial]
        assert trace["stages"]["agent_decisions"][-1]["outcome"] == "fallback"


@pytest.mark.parametrize("revoke", [False, True])
def test_feedback_vector_outage_keeps_refusal_without_regeneration(monkeypatch, revoke):
    def hook(guard, count):
        if count == 2:
            if revoke: guard.allowed = False
            raise VectorStoreUnavailable(PRIVATE)
    service, retrieval, _, calls, _, _ = feedback_setup(monkeypatch, search_hook=hook)
    if revoke:
        with pytest.raises(AuthorizationDenied): feedback(service)
    else:
        result, trace = feedback(service)
        assert not result.answerable and not result.citations and outcome(trace) == "fallback"
    assert len(retrieval.calls) == 2 and calls == []
