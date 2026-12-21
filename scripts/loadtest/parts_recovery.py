"""Probe only newly created, explicitly selected test sessions in the disposable lab."""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from uuid import UUID

import requests
from lab import fresh_library, query, run, sql, wait_uploads
from permissions import wait_sql
from probe import WEB, call, document, save, token
from resumable import PART, parts, put, reserve
from single import submit, verify


def inspect(path, abort=False):
    uid = UUID(path.split("/")[1])
    row = query(
        f"""SELECT id,tenant,object_key,provider_id,state FROM uploads.sessions WHERE id='{uid}'"""
    )[0]
    assert row["object_key"].startswith(f"uploads/v1/{row['tenant']}/{uid}/")
    code = """
import json,sys,boto3
from pathlib import Path
def secret(k):return Path("/run/secrets",k).read_text().strip()
s=boto3.client("s3",endpoint_url="http://contract-originals:9000",region_name="us-east-1",
 aws_access_key_id=secret("originals_admin"),aws_secret_access_key=secret("originals_password"))
r,abort=json.load(sys.stdin)
key=r["object_key"]
bucket="contract-staging"
if abort:
 assert r["state"]=="parts" and r["provider_id"]
 s.abort_multipart_upload(Bucket=bucket,Key=key,UploadId=r["provider_id"])
versions=s.list_object_versions(Bucket=bucket,Prefix=key)
print(json.dumps([len(versions.get("Versions",[])),len(s.list_multipart_uploads(Bucket=bucket,Prefix=key).get("Uploads",[]))]))
"""
    return json.loads(
        run(
            ["run", "--no-deps", "-T", "storage-probe", "python", "-c", code],
            capture=True,
            stdin=json.dumps([row, abort]),
        )
    )


def crash(s, lib):
    data = document("interrupted-merge")
    path = reserve(s, lib, data)
    uid = UUID(path.split("/")[1])
    put(s, path, data, 1)
    sql(f"""CREATE FUNCTION uploads.lab_merge_wait() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN PERFORM pg_sleep(20); RETURN NEW; END $$;
        CREATE TRIGGER lab_merge_wait BEFORE UPDATE OF merged_version ON uploads.sessions
        FOR EACH ROW WHEN (NEW.id='{uid}' AND new.merged_version IS NOT NULL) EXECUTE FUNCTION uploads.lab_merge_wait();""")
    killed = False
    try:
        with ThreadPoolExecutor(1) as pool:
            response = pool.submit(
                s.post, WEB + "/api/" + path + "/complete", timeout=40
            )
            wait_sql("""SELECT EXISTS(SELECT FROM pg_stat_activity WHERE usename='upload_app'
                      AND query like 'UPDATE uploads.sessions SET merged_version=%' AND wait_event='PgSleep')""")
            run(["kill", "--signal", "SIGKILL", "uploads"])
            killed = True
            try:
                assert response.result().status_code in (502, 503, 504)
            except requests.ConnectionError:
                pass
    finally:
        sql(
            "DROP TRIGGER IF EXISTS lab_merge_wait ON uploads.sessions; DROP FUNCTION IF EXISTS uploads.lab_merge_wait()"
        )
        if killed:
            run(["start", "uploads"])
            wait_uploads()
    assert inspect(path) == [1, 0]
    assert call(s, path)["state"] == "merging"
    assert call(s, path + "/complete", "POST")["sha256"] == sha256(data).hexdigest()
    r = submit(s, path)
    assert submit(s, path)["version_id"] == r["version_id"]
    verify(s, r, data)
    assert inspect(path) == [1, 0]
    save("merge-process-exit", {"path": path, "fixed": True, "receipt": r})


def main():
    s = token("writer")
    lib = fresh_library()
    data = document("lost-handle") + bytes(PART)
    p = reserve(s, lib, data)
    put(s, p, data, 2)
    assert parts(s, p)["missing"] == [1]
    assert inspect(p, True) == [0, 0]
    assert parts(s, p)["missing"] == [1, 2]
    put(s, p, data[:-1] + b"?", 2, 409)
    put(s, p, data, 1)
    put(s, p, data, 2)
    assert call(s, p + "/complete", "POST")["sha256"] == sha256(data).hexdigest()
    put(s, p, data, 2)
    put(s, p, data[:-1] + b"?", 2, 409)
    assert inspect(p) == [1, 0]
    save("handle-recovery", {"id": p, "recovered": True})
    crash(s, lib)


if __name__ == "__main__":
    main()
