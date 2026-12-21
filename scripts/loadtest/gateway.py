"""Assert the complete public config and the protected, same-origin upload surface."""

import requests
from lab import KC, WEB
from probe import save

FIELDS = {
    "issuer",
    "client_id",
    "max_upload_bytes",
    "base_path",
    "workspaces",
    "analysis_provider",
    "upload_paused",
    "upload_service",
    "batch_import",
}


def check():
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(WEB + "/ui/config", timeout=10)
        response.raise_for_status()
        assert "no-store" in response.headers.get("Cache-Control", "")
        config = response.json()
        assert set(config) == FIELDS
        assert config["issuer"] == KC + "/realms/contracts"
        assert config["base_path"] == "" and config["max_upload_bytes"] == 20 << 20
        assert (
            config["upload_service"]
            and config["batch_import"]
            and not config["upload_paused"]
        )
        assert config["workspaces"] == [] and not config["analysis_provider"]
        uid = "11111111-1111-4111-8111-111111111111"
        results = {}
        for path, method in [
            (f"uploads/{uid}/parts", "GET"),
            (f"uploads/{uid}/parts/1", "PUT"),
            (f"uploads/{uid}/complete", "POST"),
            (f"uploads/{uid}/cancel", "POST"),
            ("uploads", "GET"),
            (f"uploads/{uid}/delegation", "POST"),
            (f"imports/{uid}/delegations", "POST"),
            *(
                (f"{scope}/{uid}/{action}", "POST")
                for scope in ("uploads", "imports")
                for action in ("dispatch", "revoke", "replay")
            ),
            (f"imports/{uid}/pause", "POST"),
            (f"imports/{uid}/failures.csv", "GET"),
        ]:
            r = session.request(method, WEB + "/api/" + path, timeout=10)
            assert r.status_code == 401 and set(r.json()) == {
                "code",
                "detail",
                "request_id",
                "retryable",
            }
            assert "no-store" in r.headers.get("Cache-Control", "")
            results[path] = r.status_code
        save("gateway", {"fields": sorted(config), "anonymous": results})


if __name__ == "__main__":
    check()
