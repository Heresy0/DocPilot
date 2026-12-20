"""Exercise token expiry and dependency failures in the private synthetic realm."""

import base64
import json
import time
from uuid import UUID

import requests
from atomic import tally
from lab import KC, LAB, run, sql, wait_uploads
from permissions import pause_acceptance, redact, resume_acceptance
from probe import WEB, call, create, document, save, spec, token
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
    return short


def main():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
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
    record = submit(s, path)
    assert record["number"] == 1
    save(
        "auth-outage",
        {
            "expired": True,
            "expired_before_commit": True,
            "jwks": True,
            "acl": True,
            "recovery": record,
        },
    )


if __name__ == "__main__":
    main()
