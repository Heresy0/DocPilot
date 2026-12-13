"""Protect the standalone contract build and its authorization boundary."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import json

from backend.app.api.frontend import frontend_config
from backend.app.contracts.main import app
from backend.app.knowledge.retrieval.milvus_store import MilvusVectorStore
from backend.app.security.retrieval_scope import RetrievalScope


def test_standalone_application():
    root = Path(__file__).resolve().parents[1] / "backend/app"
    assert not (root / "manufacturing").exists()
    assert not (root / "integrations").exists()
    paths = set(app.openapi()["paths"])
    assert all("manufacturing" not in path for path in paths)
    assert all(path.startswith("/api/contract") for path in paths)
    assert {"/api/contract-tasks", "/api/contract-query-traces", "/api/contract-libraries/{library_id}/access"} <= paths
    config = SimpleNamespace(oidc_issuer="https://example.org/realm", oidc_frontend_client_id="contracts",
                             max_upload_bytes=1000, unified_workspace_navigation=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=config)), scope={})
    assert json.loads(frontend_config(request).body)["workspaces"] == []


def test_vector_search_requires_authorized_library_and_generation(monkeypatch):
    store = MilvusVectorStore(SimpleNamespace(milvus_uri="http://localhost", milvus_collection="test", milvus_token=""))
    calls = []
    monkeypatch.setattr(store, "_call", lambda *args, **kwargs: calls.append(kwargs) or [])
    tenant, library = uuid4(), uuid4()
    scope = RetrievalScope(tenant, library)
    generation = uuid4().hex
    assert not scope.contains(uuid4(), library)
    assert not scope.contains(tenant, uuid4())
    assert not store.search(scope=RetrievalScope(tenant), generations=[generation], vector=[], limit=1)
    assert not store.search(scope=scope, generations=[], vector=[], limit=1)
    assert not calls
    store.search(scope=scope, generations=[generation], vector=[0.1] * 1024, limit=1)
    assert len(calls) == 1
    assert all(str(value) in calls[0]["filter"] for value in (tenant, library, generation))
