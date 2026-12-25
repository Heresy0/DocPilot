"""Exercise token expiry and dependency failures in the private synthetic realm."""

import base64
import json
import os
import subprocess
import time

import requests
from lab import KC, LAB, ROOT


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
