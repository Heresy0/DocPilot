"""Failure injection restricted to newly generated synthetic objects in this lab."""

import json
import re
from uuid import UUID

from lab import query, run, sql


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
