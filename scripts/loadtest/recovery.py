"""Single operation recovery and a reusable dropped-response probe for batch rows."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import requests
from atomic import inject, tally, triggers
from lab import LAB, run, sql
from permissions import wait_sql
from probe import WEB, call, create, document, save, spec, token, wait
from single import stage, submit, verify


def inventory():
    return json.loads(
        run(["run", "--rm", "--no-deps", "-T", "reconcile"], capture=True)
    )


def lost(s, path):
    uid = str(UUID(path.split("/")[1]))
    env = {
        **os.environ,
        "LAB_AUTHORIZATION": s.headers["Authorization"],
        "LAB_STAGED_ID": uid,
    }
    subprocess.run(
        [
            str(LAB / "upload-test.exe"),
            "-test.run",
            "^TestLostHTTPResponse$",
            "-test.v",
        ],
        check=True,
        env=env,
        timeout=80,
    )
    receipt = submit(s, path)
    assert receipt["number"] >= 1
    return receipt


def single(s, lib):
    report = {}
    for step in ("lost", "unknown", "crash"):
        cid = create(s, lib)
        data = document(step)
        path = stage(s, spec(lib, cid, data), data)
        uid = str(UUID(path.split("/")[1]))
        if step == "lost":
            record = lost(s, path)
        if step == "unknown":
            sql("""CREATE OR REPLACE FUNCTION uploads.lab_defer() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'lab deferred failure'; END $$;
                CREATE CONSTRAINT TRIGGER lab_defer AFTER UPDATE ON uploads.sessions
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.state='accepted')
                EXECUTE FUNCTION uploads.lab_defer()""")
            try:
                call(s, path + "/submit", "POST", status=(503,))
            finally:
                sql("DROP TRIGGER IF EXISTS lab_defer ON uploads.sessions")
            unknown = call(s, path)
            assert unknown["registration"] == "unknown" and not unknown.get("receipt")
            assert set(tally(cid, uid).values()) == {0}
            run(["run", "--rm", "--no-deps", "cleanup", "--apply"])
            assert (
                sql(f"SELECT NOT cleaned FROM uploads.sessions WHERE id='{uid}'") == "t"
            )
            record = submit(s, path)
        if step == "crash":
            triggers(True)
            inject("delay")
            try:
                with ThreadPoolExecutor(1) as pool:
                    fut = pool.submit(
                        s.post, WEB + "/api/" + path + "/submit", timeout=35
                    )
                    wait_sql(
                        "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE usename='upload_app' AND wait_event='PgSleep')"
                    )
                    run(["kill", "uploads"])
                    try:
                        assert fut.result().status_code >= 500
                    except requests.ConnectionError:
                        pass
            finally:
                triggers(False)
                run(["up", "-d", "--no-deps", "--no-build", "uploads"])
            assert set(tally(cid, uid).values()) == {0}
            assert call(s, path)["state"] == "submitting"
            call(s, path + "/submit", "POST", status=(409,))
            # Accelerate only this operation's elapsed timeout, after confirming
            # the owning process exited and no transaction committed.
            sql(
                f"UPDATE uploads.sessions SET changed=now()-interval '11 minutes' WHERE id='{uid}' AND state='submitting'"
            )
            diff = inventory()
            kinds = {d["kind"] for d in diff["differences"] if d.get("session") == uid}
            assert kinds == {"deferred_local", "deferred_formal", "check_submitting"}, (
                kinds
            )
            report["interrupted"] = diff
            record = submit(s, path)
        wait(s, cid, record["version_id"])
        verify(s, record, data)
        assert submit(s, path)["task_id"] == record["task_id"]
        assert set(tally(cid, uid).values()) == {1}
        report[step] = {"id": uid, "receipt": record}
        print(step, "ok", flush=True)
    report["restored"] = inventory()
    assert all(r.get("session") != uid for r in report["restored"]["differences"])
    save("recovery", report)


if __name__ == "__main__":
    s = token("writer")
    single(s, call(s, "contract-libraries")[0]["id"])
