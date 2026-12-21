"""Synthetic fault injection only in the disconnected drill project."""
import json
import re
import time

from backup import sql
from cleanup import run_cleanup, samples
from stack import Failure, require, run


def isolated(s):
    require(re.fullmatch("docpilot-drill-[a-f0-9]{14}", s.project)
            and all(n["internal"] for n in s.config()["networks"].values()), "Expected disposable networks")


def faults(s):
    isolated(s)
    from release import up, retry
    for statement in ("UPDATE uploads.sessions SET cleaned=true", "DELETE FROM public.contract_versions",
                      "SELECT * FROM uploads.sessions", "SELECT * FROM public.contract_tasks"):
        try:
            sql(s, "SET ROLE upload_sweeper; " + statement)
        except Failure:
            continue
        raise Failure("Excessive cleaner permissions")
    sql(s, """INSERT INTO uploads.sessions(id,tenant,actor,request_key,spec,bytes,state,changed,expires)
        SELECT gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),x,'{}',100,x,
               now()-interval '2 days',now()-interval '1 day' FROM unnest(ARRAY[
               'unknown','submitting','legacy_pending','queued','blocked','retry','parts']) x;
        UPDATE uploads.sessions SET object_key='uploads/v1/'||tenant||'/'||id||'/'||gen_random_uuid()
         WHERE state='parts'""")
    key = sql(s, "SELECT object_key FROM uploads.sessions WHERE state='parts'")
    code = """
import boto3,sys,json
a,b,key=json.load(sys.stdin)
c=boto3.client("s3",endpoint_url="http://contract-originals:9000",region_name="us-east-1",
               aws_access_key_id=a,aws_secret_access_key=b)
k=dict(Bucket="contract-staging",Key=key)
for i in range(2): c.put_object(**k,Body=b"synthetic")
c.delete_object(**k)
u=c.create_multipart_upload(**k)["UploadId"]
c.upload_part(**k,PartNumber=1,UploadId=u,Body=b"synthetic")
"""
    payload = [(s.private / ("object_"+k+".key")).read_text() for k in ("admin", "password")]
    s.compose("run", "--rm", "--no-deps", "-T", "api", "python", "-c", code,
              data=json.dumps([*payload, key]).encode())
    preview = run_cleanup(s)
    require(preview["sessions"] == 1 and preview["objects"] == 4, "Versions, delete marker or part missing")
    # Same revision, different changed timestamp, as on part reservation.
    require(sql(s, """DO $$
        DECLARE c record;
        BEGIN
         SELECT * INTO STRICT c FROM uploads.cleanup_candidates;
         UPDATE uploads.sessions SET changed=now() WHERE id=c.id;
         IF uploads.cleanup_step(c.id,c.revision,c.changed,c.object_key,false) IS NOT NULL
           THEN RAISE EXCEPTION 'stale claim'; END IF;
        END $$; SELECT count(*) FROM uploads.cleanup_candidates""") == "0", "Active part reclaimed")
    sql(s, "UPDATE uploads.sessions SET changed=now()-interval '1 day' WHERE state='parts'")
    run_cleanup(s)
    s.compose("stop", "contract-originals")
    try:
        run_cleanup(s, apply=True)
    except Failure:
        pass
    else:
        raise Failure("Cleaner succeeded without storage")
    require(sql(s, "SELECT count(*) FROM uploads.sessions WHERE NOT cleaned AND state='expired'") == "1",
            "Lost reservation during storage failure")
    up(s, "contract-originals")
    run_cleanup(s)
    # Explicitly kill a running cleaner while it holds the advisory lock.
    sql(s, """CREATE FUNCTION public.delay_cleaner() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN PERFORM pg_sleep(30); RETURN NEW; END $$;
               CREATE TRIGGER delay_cleaner BEFORE UPDATE OF cleaned ON uploads.sessions
               FOR EACH ROW EXECUTE FUNCTION public.delay_cleaner()""")
    cid = s.compose("run", "--rm", "-d", "--no-deps", "upload-cleaner", "clean", "--apply")
    require(re.fullmatch("[a-f0-9]{64}", cid), "Unexpected cleaner ID")
    def held():
        require(sql(s, "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND objid=428191 AND granted") == "1",
                "Expected cleaner lock")
    retry(held, 15)
    run("docker", "kill", cid)
    sql(s, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename='upload_sweeper'")
    sql(s, "DROP TRIGGER delay_cleaner ON uploads.sessions; DROP FUNCTION public.delay_cleaner()")
    retry(lambda: require(sql(s, "SELECT pg_try_advisory_lock(428191)") == "t", "Leaked lock"), 15)
    # Simulate losing PostgreSQL between object removal and durable release.
    sql(s, """CREATE FUNCTION public.break_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN RAISE EXCEPTION 'synthetic failure'; END $$;
               CREATE TRIGGER interrupt BEFORE UPDATE OF cleaned ON uploads.sessions
               FOR EACH ROW EXECUTE FUNCTION public.break_cleanup()""")
    try:
        run_cleanup(s, apply=True)
    except Failure:
        pass
    else:
        raise Failure("Missing finalization failure")
    sql(s, "DROP TRIGGER interrupt ON uploads.sessions; DROP FUNCTION public.break_cleanup()")
    require(run_cleanup(s)["objects"] == 0, "Partial object deletion")
    require(run_cleanup(s, apply=True)["bytes"] == 100, "Reservation recovery failed")
    require(run_cleanup(s, apply=True, scheduled=True)["sessions"] == 0, "Duplicate release")
    require(sql(s, "SELECT count(*) FROM uploads.sessions WHERE NOT cleaned") == "6", "Protected row changed")
    sql(s, """INSERT INTO uploads.sessions(id,tenant,actor,request_key,spec,bytes,changed,expires)
         SELECT gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),n::text,'{}',4096,
         now()-interval '2 days',now()-interval '1 day' FROM generate_series(1,505) n""")
    result = run_cleanup(s, apply=True, scheduled=True)
    require(result["sessions"] == 505 and result["bytes"] == 505*4096, "Batch mismatch")
    lines = samples(s, s.config()["services"]["uploads"], int(time.time()))
    require("docpilot_upload_used_bytes 600" in lines and "docpilot_upload_cleanup_failures_total 2" in lines
            and "docpilot_upload_cleanup_consecutive_failures 0" in lines
            and any(x.startswith("docpilot_upload_disk_time ") for x in lines), "Incorrect measurements")
    print("Staging version, marker, multipart, crash recovery and two batches OK", flush=True)


def business(s):
    isolated(s)
    def inventory():
        # Hash all rows, including receipts and idempotency keys. Only cleaned may change.
        return [sql(s, "SELECT md5(string_agg((to_jsonb(t)-'cleaned')::text,'' ORDER BY (to_jsonb(t)-'cleaned')::text)) FROM "
                    + table + " t") for table in ("uploads.sessions", "uploads.dispatches", "contract_versions",
                    "contract_tasks", "contract_audit", "contract_chunks", "outbox_events")]
    before = inventory()
    preview = run_cleanup(s)
    require(preview["sessions"] == 17 and preview["bytes"] > 0, "Archive cleanup scope")
    require(run_cleanup(s, apply=True) == preview and run_cleanup(s, apply=True, scheduled=True)["sessions"] == 0,
            "Idempotent cleanup mismatch")
    require(inventory() == before, "Business records changed")
    s.compose("run", "--rm", "--no-deps", "-T", "api", "python", "-m", "backend.app.contracts",
              "originals", "--mode", "check")
    print("17 receipts, tasks, versions, original checksums, chunks and audit preserved", flush=True)


def quota_http(s, password, network, image):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    isolated(s)
    require(network == s.project + "_web", "Unexpected test network")
    login = Path(__file__).with_name("tunnel_probe.py").read_text().split('if __name__ == "__main__":')[0]
    probe = Path(__file__).with_name("quota_http.py").read_text()

    def phase(name, data=None):
        command = login + f"\nphase={name!r}\ndata={data!r}\n" + probe
        result = run("docker", "run", "--rm", "--pull=never", "--read-only", "-i", "--tmpfs",
                     "/tmp:size=16m", "--memory=192m", "--network", network, "--entrypoint", "python",
                     image, "-B", "-c", command, data=password.encode(), env=s.env)
        return json.loads(result.splitlines()[-1])

    def seed(count, size):
        sql(s, f"""INSERT INTO uploads.sessions(id,tenant,actor,request_key,spec,bytes,changed,expires)
          SELECT gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),x::text,'{{}}',{size},
          now()-interval '2 days',now()-interval '1 day' FROM generate_series(1,{count}) x""")

    seed(128, 16 << 20)
    info = phase("reject")
    metrics = s.compose("exec", "-T", "api", "python", "-c",
                        "import requests; print(requests.get('http://uploads:9091/metrics',timeout=4).text)")
    require("docpilot_upload_quota_rejections_total 1" in metrics.splitlines(), "Missing quota-specific 429")
    require(run_cleanup(s, apply=True, scheduled=True)["bytes"] == 2 << 30, "Budget not released")
    op = phase("first", info)
    seed(100, 512)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sweep = pool.submit(run_cleanup, s, apply=True, scheduled=True)
        require(phase("resume", op) == op and sweep.result()["sessions"] == 100, "Resume interrupted")
    require(sql(s, "SELECT count(*) FROM uploads.sessions WHERE NOT cleaned AND state='staged'") == "1",
            "Live session lost")
    print("Quota 429, 2 GiB release, retry, resume during cleanup and merge OK", flush=True)
