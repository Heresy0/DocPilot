"""The two applications share libraries, never routers, browser settings or databases."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app.main import create_app as create_knowledge
from backend.app.contracts.main import create_app as create_contracts


def test_applications_expose_only_their_own_api():
    knowledge, contracts = create_knowledge(), create_contracts()
    kb = set(knowledge.openapi()["paths"])
    archive = set(contracts.openapi()["paths"])
    assert {"/api/qa", "/api/knowledge-bases"} <= kb
    assert "/api/contracts" in archive
    assert not kb & archive
    assert all(not path.startswith(("/erp", "/mes", "/api/manufacturing")) for path in kb | archive)


def test_browser_configuration_does_not_cross_application_boundaries():
    knowledge, contracts = create_knowledge(), create_contracts()
    # Skip lifespan here. No database, external credentials or model is needed for public configuration.
    for app, name in ((knowledge, "knowledge"), (contracts, "contracts")):
        app.state.settings = SimpleNamespace(
            oidc_issuer="https://example.invalid/" + name, oidc_frontend_client_id=name,
            max_upload_bytes=2048, database_url="private-db", chat_api_key="private-key",
        )
    contracts.state.synthesis = SimpleNamespace(provider="qwen")
    for app, name in ((contracts, "contracts"), (knowledge, "knowledge")):
        client = TestClient(app)
        try:
            response = client.get("/ui/config")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            expected = {"issuer": "https://example.invalid/" + name, "client_id": name,
                        "max_upload_bytes": 2048, "base_path": "", "workspaces": []}
            if app is contracts:
                expected["analysis_provider"] = "qwen"
            assert response.json() == expected
        finally:
            client.close()
