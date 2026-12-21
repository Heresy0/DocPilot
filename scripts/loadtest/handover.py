"""The old API runs only on the private test network with its stage-four binary."""

import base64
import json
from uuid import uuid4

from lab import fresh_library, run, sql
from probe import call, create, document, key, save, spec, token, wait
from single import verify


def sync(s, op, data=None):
    code = """
import base64,json,sys,httpx
auth,op,raw=json.load(sys.stdin)
with httpx.Client(base_url="http://uploads-sync:8080/api/",headers={"Authorization":auth},timeout=20,trust_env=False) as c:
 if raw:
  r=c.post("uploads",headers={"Idempotency-Key":op["key"]},json=op["spec"])
  assert r.status_code==200,r.status_code
  u="uploads/"+r.json()["id"]
  r=c.put(u+"/content",content=base64.b64decode(raw))
  assert r.status_code==200,r.status_code
  print(json.dumps(u))
 else:
  r=c.post(op+"/submit")
  print(json.dumps([r.status_code,r.json().get("receipt")]))
"""
    payload = json.dumps(
        [
            s.headers["Authorization"],
            op,
            base64.b64encode(data).decode() if data else None,
        ]
    )
    return json.loads(
        run(["exec", "-T", "api", "python", "-c", code], capture=True, stdin=payload)
    )


def mode(target):
    run(["mode", "paused"])
    run(["mode", target])
    assert sql("SELECT mode FROM uploads.writer") == target


def roles(active):
    for role in ["upload_front", "upload_app", "upload_worker", "upload_relay"]:
        for table in [
            "contracts",
            "contract_versions",
            "contract_tasks",
            "contract_outbox",
            "contract_audit",
        ]:
            assert sql(
                f"SELECT has_any_column_privilege('{role}','public.{table}','INSERT')"
            ) == ("t" if active == role else "f"), (role, table)
        assert (
            sql(
                f"SELECT has_column_privilege('{role}','public.contracts','current_version_id','UPDATE')"
            )
            == "f"
        )


def check():
    s = token("writer")
    assert sql("SELECT mode FROM uploads.writer") == "go"
    lib = fresh_library()
    data = document("switch")
    cid = create(s, lib)
    payload = spec(lib, cid, data)
    call(s, "uploads", "POST", headers=key(), json=payload, status=(409,))
    u = sync(s, {"key": str(uuid4()), "spec": payload}, data)
    status, receipt = sync(s, u)
    assert status == 202
    wait(s, cid, receipt["version_id"])
    verify(s, receipt, data)
    pending = sync(
        s, {"key": str(uuid4()), "spec": spec(lib, create(s, lib), data)}, data
    )
    mode("async")
    assert sync(s, pending)[0] == 409
    call(s, pending + "/submit", "POST", status=(409,))
    assert call(s, pending)["state"] == "staged"
    assert call(s, u)["receipt"]["version_id"] == receipt["version_id"]
    assert sql("SELECT count(*) FROM uploads.dispatches") == "0"
    save("sync-handover", {"registered": u, "pending": pending})
    roles("upload_worker")
    print("old and new writers mutually exclusive, stage retained")


if __name__ == "__main__":
    check()
