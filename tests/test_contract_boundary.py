"""Protect the standalone contract build and its authorization boundary."""
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from backend.app.api.frontend import browser_settings
from backend.app.contracts.main import app
from backend.app.retrieval.milvus_store import MilvusVectorStore
from backend.app.security.retrieval_scope import RetrievalScope


def test_standalone_application():
    root = Path(__file__).resolve().parents[1] / "backend/app"
    assert not (root / "manufacturing").exists()
    assert not (root / "integrations").exists()
    assert not (root / "knowledge").exists()
    assert not (root / "main.py").exists()
    assert not (root / "static" / "index.html").exists()
    assert not (root / "static" / "auth.js").exists()
    assert not (root / "contracts/static/index.html").exists()
    resources = {route.path for route in app.routes if hasattr(route, "path")}
    assert "/" not in resources and "/ui/assets/{name}" not in resources
    assert {"/ui/config", "/health/ready", "/health/dependencies", "/metrics"} <= resources
    assert not (root / "api" / "qa.py").exists()
    paths = set(app.openapi()["paths"])
    assert all("manufacturing" not in path for path in paths)
    assert all(path.startswith("/api/contract") for path in paths)
    assert {"/api/contract-tasks", "/api/contract-query-traces", "/api/contract-libraries/{library_id}/access"} <= paths
    config = SimpleNamespace(oidc_issuer="https://example.org/realm", oidc_frontend_client_id="contracts",
                             max_upload_bytes=1000, unified_workspace_navigation=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=config)), scope={})
    assert browser_settings(request)["workspaces"] == []


def test_frontend_inventory_covers_published_contract_operations():
    plan = (Path(__file__).resolve().parents[1] / "FRONTEND_PLAN.md").read_text("utf-8")
    documented = re.findall(r"^\| [ADQRT]\d{2} \| `([A-Z]+) (/api/[\w/{}-]+)` \|", plan, re.MULTILINE)
    published = {(method.upper(), path) for path, operations in app.openapi()["paths"].items()
                 for method in operations if method in {"get", "post", "patch", "put", "delete"}}
    assert documented and len(documented) == len(published)
    assert set(documented) == published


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


def test_contract_schema_has_only_contract_and_access_tables():
    from backend.app.contracts.models import ContractBase

    names = set(ContractBase.metadata.tables)
    access = {
        "tenants", "users", "departments", "department_memberships", "knowledge_bases",
        "knowledge_base_user_grants", "knowledge_base_department_grants",
    }
    assert access | {"contracts", "contract_versions", "contract_chunks"} <= names
    assert all(name in access or name == "contracts" or name.startswith("contract_") for name in names)
