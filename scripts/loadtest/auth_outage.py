"""Exercise token expiry and dependency failures in the private synthetic realm."""

import argparse
import base64
import json
import os
import subprocess
import time
from uuid import UUID

import requests
from atomic import tally
from lab import KC, LAB, ROOT, fresh_library, run, sql, wait_uploads
from permissions import pause_acceptance, redact, resume_acceptance
from probe import WEB, call, create, document, save, spec, token, wait
from serial import reload_api
from single import stage, submit


def short_lived():
    values = dict(
        line.split("=", 1) for line in (LAB / "lab.env").read_text().splitlines()
    )
    client = requests.Session()
    client.trust_env = False
    response = client.post(
        KC + "/realms/master/protocol/openid-connect/token",
        timeout=15,
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": "contracts-admin",
            "password": values["CONTRACT_KEYCLOAK_ADMIN_PASSWORD"],
        },
    )
    response.raise_for_status()
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    url = KC + "/admin/realms/contracts"
    old = client.get(url, timeout=15).json()["accessTokenLifespan"]
    user = next(
        u
        for u in json.loads((LAB / "realm.json").read_text())["users"]
        if u["username"] == "writer"
    )
    short = requests.Session()
    short.trust_env = False
    try:
        client.put(url, json={"accessTokenLifespan": 5}, timeout=15).raise_for_status()
        result = short.post(
            KC + "/realms/contracts/protocol/openid-connect/token",
            timeout=10,
            data={
                "username": "writer",
                "password": user["credentials"][0]["value"],
                "client_id": "contract-workspace",
                "grant_type": "password",
            },
        )
        result.raise_for_status()
        raw = result.json()["access_token"]
        times = json.loads(base64.urlsafe_b64decode(raw.split(".")[1] + "==="))
        assert times["exp"] - times["iat"] == 5
        short.headers["Authorization"] = "Bearer " + raw
    finally:
        client.put(
            url, json={"accessTokenLifespan": old}, timeout=15
        ).raise_for_status()
        assert client.get(url, timeout=15).json()["accessTokenLifespan"] == old
    return short


def verify_jwks_recovery(s):
    # Exercise the real Go verifier in a separate test process. The current
    # API remains running with its own warm JWKS cache and original settings.
    with requests.Session() as public:
        public.trust_env = False
        keys = public.get(
            KC + "/realms/contracts/protocol/openid-connect/certs",
            timeout=10,
            allow_redirects=False,
        )
        assert keys.status_code == 200
    writer = next(
        u
        for u in json.loads((LAB / "realm.json").read_text())["users"]
        if u["username"] == "writer"
    )
    probe = LAB / (
        "identity-test-" + str(time.time_ns()) + (".exe" if os.name == "nt" else "")
    )
    subprocess.run(
        ["go", "test", "-c", "-o", str(probe), "./internal/platform"],
        cwd=ROOT / "services/go",
        check=True,
        timeout=90,
        env=dict(os.environ, GOPROXY="off", GOTOOLCHAIN="local", GOMAXPROCS="2"),
    )
    payload = {
        "Subject": writer["id"],
        "Token": s.headers["Authorization"].split(" ", 1)[1],
        "Keys": keys.json(),
    }
    result = subprocess.run(
        [str(probe), "-test.run", "^TestIsolatedJWKSRecovery$", "-test.v"],
        check=True,
        timeout=25,
        env=dict(os.environ, DOC_PILOT_IDENTITY_LAB="1"),
        text=True,
        input=json.dumps(payload),
        stdout=subprocess.PIPE,
    )
    assert "--- PASS: TestIsolatedJWKSRecovery" in result.stdout
    print("Go middleware rejected a cold JWKS 503 and recovered the original subject")


def jwks_outage(s, path, cid):
    override = LAB / "jwks-outage.yml"
    override.write_text("""services:
  uploads:
    environment:
      CONTRACT_OIDC_JWKS_URL: http://keycloak:1/unavailable
""")
    try:
        run(
            [
                "-f",
                str(override),
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--force-recreate",
                "uploads",
            ]
        )
        wait_uploads()
        redact(s, path, status=(401, 503))
        redact(s, path + "/submit", "POST", status=(401, 503))
        assert not call(s, "contracts/" + cid)["versions"]
    finally:
        reload_api()


def main(keep_service):
    s = token("writer")
    lib = fresh_library()
    cid = create(s, lib)
    data = document("outage")
    path = stage(s, spec(lib, cid, data), data)
    uid = str(UUID(path.split("/")[1]))
    # Hold the final UPDATE until a previously verified access token expires.
    # The transaction must roll back even though file I/O already succeeded.
    pause_acceptance(uid)
    try:
        short = short_lived()
        for _ in range(40):
            if short.get(WEB + "/api/" + path, timeout=5).status_code == 200:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("short token did not become valid")
        redact(short, path + "/submit", "POST", status=(401,))
        assert set(tally(cid, uid).values()) == {0}
        assert (
            sql(f"""SELECT s.state='staged' AND s.failure=401 AND c.verified IS NOT NULL
                       FROM uploads.sessions s JOIN uploads.candidates c ON c.session_id=s.id
                       WHERE s.id='{uid}'""")
            == "t"
        )
    finally:
        resume_acceptance()
    redact(short, path, status=(401,))
    redact(short, path + "/submit", "POST", status=(401,))
    call(short, "contracts/" + cid, status=(401,))
    try:
        sql(
            "REVOKE EXECUTE ON FUNCTION uploads.can_edit(uuid,uuid,uuid,boolean) FROM upload_app"
        )
        redact(s, path, status=(503,))
        redact(s, path + "/submit", "POST", status=(503,))
    finally:
        sql(
            "GRANT EXECUTE ON FUNCTION uploads.can_edit(uuid,uuid,uuid,boolean) TO upload_app"
        )
    assert not call(s, "contracts/" + cid)["versions"]
    if keep_service:
        verify_jwks_recovery(s)
        assert set(tally(cid, uid).values()) == {0}
    else:
        jwks_outage(s, path, cid)
    record = submit(s, path)
    assert record["number"] == 1
    assert wait(s, cid, record["version_id"])["state"] == "ready"
    assert submit(s, path)["task_id"] == record["task_id"]
    assert set(tally(cid, uid).values()) == {1}
    save(
        "auth-outage",
        {
            "expired": True,
            "expired_before_commit": True,
            "jwks": None if keep_service else True,
            "middleware_jwks_503_then_recovery": True if keep_service else None,
            "acl": True,
            "recovery": record,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--keep-service",
        action="store_true",
        help="use an offline Go build to test JWKS failure without replacing the API container",
    )
    main(parser.parse_args().keep_service)
