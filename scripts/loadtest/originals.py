"""Failure injection restricted to newly generated synthetic objects in this lab."""

import json
import re
from uuid import UUID

from atomic import inject, triggers
from lab import query, run, sql
from probe import call, create, document, save, spec, token, wait
from recovery import inventory
from single import stage, submit, verify


def mutate(path, action):
    uid = str(UUID(path.split("/")[1]))
    row = query(f"""SELECT tenant,object_key,version_id,candidate,bytes FROM uploads.sessions
        WHERE id='{uid}' AND state IN ('staged','retry') AND receipt IS NULL""")[0]
    assert row["object_key"].startswith(f"uploads/v1/{row['tenant']}/{uid}/")
    if action == "formal":
        assert re.fullmatch("[a-f0-9]{32}[.]pdf", row["candidate"])
    code = """
import boto3,json,sys
from pathlib import Path
def secret(k):return Path("/run/secrets",k).read_text().strip()
s=boto3.client("s3",endpoint_url="http://contract-originals:9000",region_name="us-east-1",
    aws_access_key_id=secret("originals_admin"),aws_secret_access_key=secret("originals_password"))
r,action=json.loads(sys.stdin.read())
args=dict(Bucket="contract-staging",Key=r["object_key"])
if action=="missing":
    s.delete_object(**args,VersionId=r["version_id"])
elif action=="newer":
    s.put_object(**args,Body=b"x"*r["bytes"])
elif action=="formal":
    s.put_object(Bucket="contract-originals",Key="contracts/v1/"+r["tenant"].replace("-","")+"/"+r["candidate"],
                 Body=b"z"*r["bytes"])
else:
    raise ValueError(action)
"""
    run(
        ["run", "--rm", "-T", "--no-deps", "storage-probe", "python", "-c", code],
        stdin=json.dumps([row, action]),
    )


def local(record, mode):
    key = sql(
        f"SELECT object_key FROM contract_versions WHERE id='{UUID(record['version_id'])}'"
    )
    assert re.fullmatch("[a-f0-9]{32}[.]pdf", key)
    code = """
from pathlib import Path
from uuid import uuid4
import sys,os
root=Path("/app/data/contracts")
key,mode=sys.argv[1:]
assert root.resolve()==root and Path(key).name==key and key.endswith(".pdf")
p=root/key
assert p.is_file() and not p.is_symlink()
if mode=="corrupt":
    # Preserve the verified original in this ephemeral test container.
    p.rename(p.with_suffix(".saved-test"))
    with p.open("xb") as f:f.write(b"damaged")
elif mode=="assert":
    assert p.read_bytes()==b"damaged"
elif mode=="missing":
    assert p.read_bytes()==b"damaged"
    p.rename(p.with_suffix(".damaged-test"))
elif mode=="compare":
    assert p.read_bytes()==p.with_suffix(".saved-test").read_bytes()
else:
    raise ValueError(mode)
"""
    run(["exec", "-T", "api", "python", "-c", code, key, mode])


def unavailable(s, path):
    run(["stop", "contract-originals"])
    try:
        call(s, path + "/submit", "POST", status=(503,))
        assert call(s, path)["state"] == "staged"
    finally:
        run(["up", "-d", "--no-deps", "--no-build", "--wait", "contract-originals"])


def faults():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    report = {}
    for case in ("newer", "missing", "unavailable", "formal"):
        data = document("storage-" + case)
        cid = create(s, lib)
        path = stage(s, spec(lib, cid, data), data)
        if case == "unavailable":
            unavailable(s, path)
        elif case == "formal":
            triggers(True)
            try:
                inject("contract_versions")
                call(s, path + "/submit", "POST", status=(503,))
            finally:
                triggers(False)
            uid = str(UUID(path.split("/")[1]))
            diff = inventory()
            assert {
                d["kind"] for d in diff["differences"] if d.get("session") == uid
            } == {"deferred_formal", "deferred_local"}
            report["rollback"] = diff
            mutate(path, case)
            call(s, path + "/submit", "POST", status=(503,))
            assert call(s, path)["registration"] == "quarantined"
            assert not call(s, "contracts/" + cid)["versions"]
            call(s, path + "/submit", "POST", status=(409,))
            report["quarantine"] = inventory()
            assert any(
                d["kind"] == "check_quarantined" and d.get("session") == uid
                for d in report["quarantine"]["differences"]
            )
            continue
        else:
            mutate(path, case)
        if case == "missing":
            call(s, path + "/submit", "POST", status=(409,))
            state = call(s, path)
            assert state["transfer"] == "waiting" and not state.get("receipt")
            assert not call(s, "contracts/" + cid)["versions"]
            call(s, path + "/content", "PUT", data=data)
        result = submit(s, path)
        wait(s, cid, result["version_id"])
        root = verify(s, result, data)
        report[case] = result
        if case == "newer":
            local(result, "corrupt")
            call(s, root + "/file", status=(503,))
            local(result, "assert")
            corrupt = inventory()
            assert any(
                d["kind"] == "local_corrupt"
                and d.get("version") == result["version_id"]
                for d in corrupt["differences"]
            )
            local(result, "missing")
            missing = inventory()
            assert any(
                d["kind"] == "local_missing"
                and d.get("version") == result["version_id"]
                for d in missing["differences"]
            )
            verify(s, result, data)
            local(result, "compare")
            report["corruption"] = corrupt
            report["missing_local"] = missing
        print(case, "recovered", flush=True)
    save("storage-faults", report)
    print(
        "missing stage, version substitution, missing local, local corruption, unavailable bucket, formal mismatch passed"
    )


if __name__ == "__main__":
    faults()
