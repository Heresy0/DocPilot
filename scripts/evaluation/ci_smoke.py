"""Drive the disposable Compose stack using a short-lived Keycloak service account."""

import base64
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import requests

from scripts.development.demo import generate
from scripts.paths import COMPOSE_DIR, REALM_TEMPLATE

COMPOSE = [
    "docker", "compose", "--project-name", "enterprise-contracts-ci",
    "--env-file", str(COMPOSE_DIR / ".env.example"), "-f", str(COMPOSE_DIR / "compose.yaml"),
    "-f", str(COMPOSE_DIR / "compose.options.yaml"), "--profile", "local-oidc",
]


def _origin(service: str, port: str, compose=None) -> str:
    address = subprocess.check_output([*(compose or COMPOSE), "port", service, port], text=True).strip()
    if not re.fullmatch(r"127\.0\.0\.1:\d{1,5}", address):
        raise RuntimeError(f"Unexpected Compose address for {service}")
    return f"http://{address}"


def _request(session, method, url, expected=200, **parameters):
    response = session.request(method, url, timeout=(3, 10), allow_redirects=False, **parameters)
    if response.status_code != expected:
        raise RuntimeError(f"{method} {response.request.path_url}: expected HTTP {expected}, got {response.status_code}")
    return response


def _verify_gateway(api):
    """Check the browser boundary before creating any authenticated session."""
    origin = api.removesuffix("/api")
    with requests.Session() as session:
        session.trust_env = False
        home = _request(session, "GET", origin + "/")
        assert "text/html" in home.headers["Content-Type"] and "DocPilot" in home.text
        assert "no-store" in home.headers["Cache-Control"]
        assert home.headers["Referrer-Policy"] == "no-referrer"
        assert home.headers["X-Content-Type-Options"] == "nosniff"
        config = _request(session, "GET", origin + "/ui/config")
        assert "no-store" in config.headers["Cache-Control"]
        settings = config.json()
        assert set(settings) == {
            "issuer", "client_id", "max_upload_bytes", "base_path", "workspaces", "analysis_provider",
            "upload_paused", "upload_service", "batch_import",
        }
        # This stack uses the legacy writer and has no Go upload service.
        assert settings["upload_paused"] is False
        assert settings["upload_service"] is False
        assert settings["batch_import"] is False
        issuer = urlsplit(settings["issuer"])
        csp = {part.strip() for part in home.headers["Content-Security-Policy"].split(";")}
        assert {"default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "frame-src blob:",
                f"connect-src 'self' {issuer.scheme}://{issuer.netloc}"} <= csp
        assets = re.findall(r'(?:src|href)="\./assets/([\w.-]+)"', home.text)
        assert {"js", "css", "svg"} <= {name.rsplit(".", 1)[-1] for name in assets}
        for name in assets:
            response = _request(session, "GET", origin + "/assets/" + name)
            assert "immutable" in response.headers["Cache-Control"] and response.content
        assert _request(session, "GET", origin + "/health/ready").json()["status"] == "ready"
        assert "no-store" in _request(session, "GET", api + "/contracts", expected=401).headers["Cache-Control"]
        for path in ("/metrics", "/health/dependencies", "/openapi.json", "/ui/assets/workspace.js",
                     "/assets/not-a-real-file.js", "/unknown"):
            response = _request(session, "GET", origin + path, expected=404)
            assert "DocPilot" not in response.text


def _token(session, keycloak, realm, **data):
    return _request(session, "POST", f"{keycloak}/realms/{realm}/protocol/openid-connect/token", data=data).json()["access_token"]


def _await_publication(session, api, task_id):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        task = _request(session, "GET", f"{api}/contract-tasks/{task_id}").json()
        if task["status"] == "succeeded":
            return
        if task["status"] == "failed":
            raise RuntimeError(f"Contract task failed in {task['stage']}")
        time.sleep(0.25)
    raise RuntimeError("Timed out waiting for the contract worker to publish the version")


def _upload_cases(session, api, workspace, cases):
    libraries = _request(session, "GET", f"{api}/contract-libraries").json()
    library_id = next(library["id"] for library in libraries if library["permission"] == "admin")
    contracts, versions = {}, {}
    for case in cases:
        number = case["number"]
        if number not in contracts:
            record = _request(session, "POST", f"{api}/contracts", expected=201, json={
                "library_id": library_id, "number": number, "title": case["title"], "kind": case["kind"],
            }).json()
            contracts[number] = record["id"]
        with (workspace / case["filename"]).open("rb") as original:
            version = _request(session, "POST", f"{api}/contracts/{contracts[number]}/versions", expected=202,
                               files={"file": (case["filename"], original, "application/pdf")},
                               data={"fields": json.dumps(case["fields"])}).json()
        assert version["number"] == case["version"]
        _await_publication(session, api, version["task"]["id"])
        versions[number, version["number"]] = version["id"]
    return contracts, versions


def _verify(session, api, workspace, contracts, versions):
    response = _request(session, "POST", f"{api}/contracts/compare", json={
        "question": "找出与明川科技有限公司签订的合同，比较付款期限。",
    }).json()
    assert response["count"] == 3 and not response["truncated"]
    rows = {row["contract_id"]: row for row in response["rows"]}
    for number, days in (("HT-001", "45"), ("HT-002", "15")):
        row = rows[contracts[number]]
        assert row["status"] == "evidence"
        assert any(quote["page"] == 2 and f"{days}日" in quote["text"] for quote in row["evidence"])
    assert rows[contracts["HT-003"]]["status"] == "insufficient_evidence"
    contract_id, version_id = contracts["HT-001"], versions["HT-001", 1]
    historical = _request(session, "POST", f"{api}/contracts/compare", json={
        "question": "查询付款期限", "contract_ids": [contract_id], "version_id": version_id,
    }).json()
    assert any(quote["page"] == 2 and "30日" in quote["text"] for quote in historical["rows"][0]["evidence"])
    original = _request(session, "GET", f"{api}/contracts/{contract_id}/versions/{version_id}/file")
    assert original.content == (workspace / "HT-001-V1.pdf").read_bytes()
    return response, historical


@contextmanager
def _authenticated_fixture(session, api, keycloak, compose, admin_username, admin_password, *, tenant_name=None):
    suffix = uuid4().hex
    client_id, client_secret = f"contract-ci-{suffix}", secrets.token_urlsafe(32)
    _request(session, "GET", f"{api}/contracts", expected=401)
    def admin_headers():
        token = _token(session, keycloak, "master", grant_type="password", client_id="admin-cli",
                       username=admin_username, password=admin_password)
        return {"Authorization": f"Bearer {token}"}

    client_path = f"{keycloak}/admin/realms/contracts/clients"
    realm = json.loads(REALM_TEMPLATE.read_text(encoding="utf-8"))
    created = _request(session, "POST", client_path, expected=201, headers=admin_headers(), json={
        "clientId": client_id, "secret": client_secret, "protocol": "openid-connect", "enabled": True,
        "publicClient": False, "serviceAccountsEnabled": True, "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False, "protocolMappers": realm["clients"][0]["protocolMappers"],
    })
    client_key = UUID(created.headers["Location"].rstrip("/").rsplit("/", 1)[-1])
    try:
        def authenticate():
            token = _token(session, keycloak, "contracts", grant_type="client_credentials",
                           client_id=client_id, client_secret=client_secret)
            session.headers["Authorization"] = f"Bearer {token}"
            return token

        token = authenticate()
        payload = token.split(".")[1]
        subject = UUID(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"])
        subprocess.run([*compose, "exec", "-T", "api", "python", "-m", "backend.app.contracts", "bootstrap",
                        "--subject", str(subject), "--tenant", tenant_name or f"Contract CI {suffix}"], check=True)
        yield authenticate
    finally:
        session.headers.pop("Authorization", None)
        _request(session, "DELETE", f"{client_path}/{client_key}", expected=204, headers=admin_headers())


def main():
    keycloak = _origin("keycloak", "8080")
    api = f"{_origin('frontend', '8080')}/api"
    _verify_gateway(api)
    with requests.Session() as session, _authenticated_fixture(
        session, api, keycloak, COMPOSE, "contracts-admin", os.environ["CONTRACT_KEYCLOAK_ADMIN_PASSWORD"],
    ), tempfile.TemporaryDirectory(prefix="contract-ci-") as directory:
        workspace = Path(directory)
        generate(workspace)
        cases = json.loads((workspace / "manifest.json").read_text(encoding="utf-8"))
        contracts, versions = _upload_cases(session, api, workspace, cases)
        _verify(session, api, workspace, contracts, versions)
    print("Verified authenticated upload, worker publication, comparison, and historical PDF retrieval")


if __name__ == "__main__":
    main()
