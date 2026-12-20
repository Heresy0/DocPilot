"""Inspect only the sessions of this synthetic stage-1 test before and after cleanup."""

import json
from uuid import UUID

from lab import LAB, query, run, sql
from probe import save


def inspect(rows, mutate=False):
    code = """
import boto3,hashlib,json,sys
from pathlib import Path
def secret(name):
    return Path("/run/secrets",name).read_text().strip()
s=boto3.client("s3",endpoint_url="http://contract-originals:9000",region_name="us-east-1",
    aws_access_key_id=secret("originals_admin"),aws_secret_access_key=secret("originals_password"))
rows,mutate=json.loads(sys.stdin.read())
bucket="contract-staging"
summary={}
for i,r in enumerate(rows):
    p="uploads/v1/"+r["tenant"]+"/"+r["id"]+"/"
    k=r["object_key"]
    assert k.startswith(p)
    if mutate:
        body=s.get_object(Bucket=bucket,Key=k,VersionId=r["version_id"])["Body"].read()
        assert len(body)==r["bytes"] and hashlib.sha256(body).hexdigest()==r["sha"]
        if i==0 and not s.list_multipart_uploads(Bucket=bucket,Prefix=k).get("Uploads"):
            s.put_object(Bucket=bucket,Key=k,Body=b"replacement")
            s.delete_object(Bucket=bucket,Key=k)
            s.create_multipart_upload(Bucket=bucket,Key=k)
    v=s.list_object_versions(Bucket=bucket,Prefix=p)
    m=s.list_multipart_uploads(Bucket=bucket,Prefix=k)
    summary[r["id"]]=[len(v.get("Versions",[])),len(v.get("DeleteMarkers",[])),len(m.get("Uploads",[]))]
summary["formal"]=len(s.list_object_versions(Bucket="contract-originals").get("Versions",[]))
print(json.dumps(summary))
"""
    return json.loads(
        run(
            ["run", "--rm", "-T", "--no-deps", "storage-probe", "python", "-c", code],
            capture=True,
            stdin=json.dumps([rows, mutate]),
        )
    )


if __name__ == "__main__":
    rows = json.loads(max(LAB.glob("stage1-*.json")).read_text("utf8"))
    ids = ",".join(f"'{UUID(r['id'])}'" for r in rows)
    applied = query(f"""SELECT id,tenant,version_id,object_key,bytes,sha FROM uploads.sessions
                        WHERE id IN ({ids}) AND state='staged' ORDER BY id""")
    assert len(rows) == len(applied) == 4
    before = inspect(applied, True)
    assert before[applied[0]["id"]] == [2, 1, 1], before
    sql(
        f"UPDATE uploads.sessions SET expires=now()-interval '1 hour' WHERE id IN ({ids}) AND state='staged'"
    )
    clean = ["run", "--rm", "--no-deps", "cleanup"]
    run(clean)
    assert inspect(applied) == before
    run(clean + ["--apply"])
    after = inspect(applied)
    assert after["formal"] == before["formal"]
    assert all(after[r["id"]] == [0, 0, 0] for r in rows)
    assert (
        sql(
            f"SELECT count(*) FROM uploads.sessions WHERE id IN ({ids}) AND cleaned AND state='expired'"
        )
        == "4"
    )
    save(
        "cleanup",
        {
            "before": before,
            "after": after,
            "staged": [
                {k: v for k, v in r.items() if k != "object_key"} for r in applied
            ],
        },
    )
    print("cleanup confirmed", len(applied))
