"""Trace both transaction boundaries, defer a failure until COMMIT, stop on
poison originals, and verify a single winning version during a mixed append."""

import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from async_drill import Op, depths, expect, gate, mq, once
from lab import query, run, sql
from measure import counts
from probe import call, save, token

SHARED = "--shared" in sys.argv
IMPORT = "public.outbox_events" if SHARED else "uploads.outbox"
SUBJECT = "subject_id" if SHARED else "session_id"


def trace(active):
    tables = [
        "public.contracts",
        "public.contract_versions",
        "public.contract_tasks",
        "public.contract_audit",
        "uploads.sessions",
        "uploads.dispatches",
        IMPORT,
    ]
    if not SHARED:
        tables.append("public.contract_outbox")
    pieces = ["BEGIN"]
    if active:
        pieces.extend(
            [
                """CREATE TABLE IF NOT EXISTS uploads.lab_tx(pid int,xid bigint,name text,action text,stamp timestamptz)""",
                """CREATE OR REPLACE FUNCTION uploads.lab_tx_record() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
            BEGIN IF session_user IN ('upload_front','upload_worker') THEN
              INSERT INTO uploads.lab_tx VALUES(pg_backend_pid(),txid_current(),TG_TABLE_NAME,TG_OP,clock_timestamp());
            END IF; RETURN NEW; END $$""",
            ]
        )
    for table in tables:
        pieces.append(f"DROP TRIGGER IF EXISTS lab_group ON {table}")
        if active:
            pieces.append(
                f"CREATE TRIGGER lab_group AFTER INSERT OR UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION uploads.lab_tx_record()"
            )
    sql(";".join(pieces + ["COMMIT"]))


def verify_trace(s):
    batch = Op(s, "batch")
    trace(True)
    try:
        since = sql("SELECT clock_timestamp()")
        batch.action()
        batch.done()
        rows = query(f"""SELECT xid,pid,array_agg(DISTINCT name) AS tables FROM uploads.lab_tx
         WHERE stamp>='{since}' GROUP BY xid,pid ORDER BY xid""")
    finally:
        trace(False)
    queue = {"sessions", "dispatches", IMPORT.split(".")[1]}
    register = {
        "contracts",
        "contract_versions",
        "contract_tasks",
        "contract_audit",
        "sessions",
        "dispatches",
        "outbox_events" if SHARED else "contract_outbox",
    }
    first = [x for x in rows if set(x["tables"]) == queue]
    second = [x for x in rows if set(x["tables"]) == register]
    assert len(first) == len(second) == 1 and first[0]["xid"] != second[0]["xid"], rows
    once(batch)
    save("tx-trace", rows)


def fail(items, enabled, deferred=True):
    sql("DROP TRIGGER IF EXISTS lab_fail_registration ON uploads.sessions")
    if enabled:
        ids = ",".join("'" + str(UUID(op.sid)) + "'" for op in items)
        mode = "CONSTRAINT" if deferred else ""
        when = "DEFERRABLE INITIALLY DEFERRED" if deferred else ""
        sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_fail_registration() RETURNS trigger LANGUAGE plpgsql AS $$
         BEGIN RAISE SQLSTATE '58000'; END $$;
         CREATE {mode} TRIGGER lab_fail_registration AFTER UPDATE ON uploads.sessions {when}
         FOR EACH ROW WHEN (NEW.state='accepted' AND NEW.id IN ({ids})) EXECUTE FUNCTION uploads.lab_fail_registration()""")


def rollback(s):
    ops = [Op(s, k) for k in ("single", "batch")]
    fail(ops, True)
    report = []
    try:
        for op in ops:
            op.action()
        for op in ops:
            expect(
                f"SELECT attempts>=1 FROM uploads.dispatches WHERE session_id='{op.sid}'"
            )
        gate(single_publish=False, batch_publish=False)
        for op in ops:
            held = op.until("retry")
            c = counts(op.lib)
            assert c["contracts"] == int(op.kind == "single") and c["created"] == int(
                op.kind == "single"
            )
            assert (
                c["versions"]
                == c["tasks"]
                == c["events"]
                == c["audits"]
                == c["receipts"]
                == 0
            )
            assert (
                held["execution"] >= 1 and not held["receipt"] and not held["cleaned"]
            )
            report.append({"during": held, "counts": c})
        run(["run", "--rm", "--no-deps", "-T", "cleanup", "--apply"])
        assert all(not op.db()["cleaned"] for op in ops)
    finally:
        fail(ops, False)
        gate(single_publish=True, batch_publish=True)
    for op, entry in zip(ops, report, strict=True):
        entry["recovered"] = op.done()
        entry["effects"] = once(op)
        assert entry["during"]["candidate"] == entry["recovered"]["candidate"]
    save("tx-rollback", report)


def exhausted(s):
    before = depths()
    ops = [Op(s, k) for k in ("single", "batch")]
    fail(ops, True, False)
    try:
        for op in ops:
            op.action()
        final = [op.until("dead", 55) for op in ops]
        for op in ops:
            expect(
                f"SELECT published_at IS NOT NULL FROM {IMPORT} WHERE {SUBJECT}='{op.sid}' ORDER BY available_at DESC LIMIT 1"
            )
        after = depths()
        schedule = []
        for op, out in zip(ops, final, strict=True):
            q = "contract.import." + op.kind + ".dead"
            assert after[q]["ready"] == before[q]["ready"] + 1
            assert (
                out["attempts"] == 4 and out["generation"] == 5 and not out["receipt"]
            )
            timeline = query(f"""SELECT event_id,available_at,published_at,attempts,
                extract(epoch FROM available_at-lag(published_at) OVER(ORDER BY available_at)) AS delay
                FROM {IMPORT} WHERE {SUBJECT}='{op.sid}' ORDER BY available_at""")
            assert len(timeline) == len({x["event_id"] for x in timeline}) == 5
            for attempt, row in enumerate(timeline[1:4]):
                assert row["delay"] >= 2**attempt - 0.3
            schedule.append(timeline)
            op.action(status=(409,))
            call(s, op.path + "/replay", "POST", (422,), json=op.payload)
    finally:
        fail(ops, False)
    recovered = []
    for op in ops:
        op.action("replay", status=(409,))
        op.action("revoke")
        assert op.db()["session"] == "dead"
        previous = op.grant
        assert op.authorize() != previous
        op.action(status=(409,))
        op.action("replay")
        op.action("replay")
        state = op.done()
        assert state["generation"] == 6 and state["attempts"] == 1
        recovered.append(once(op))
    save(
        "tx-dead",
        {
            "before": before,
            "dead": final,
            "after": after,
            "schedule": schedule,
            "recovered": recovered,
        },
    )


def pressure(s):
    """A full document lane holds normal batch work but not dead letters."""
    limit = int(sql("SELECT document_backlog_limit FROM uploads.flow"))
    poison, held, live = Op(s, "batch"), Op(s, "batch"), Op(s, "single")
    queue = "contract.import.batch.dead"
    before = depths()[queue]["ready"]
    fail([poison], True, False)
    try:
        # The fourth delivery may reach RabbitMQ, but only let it run after
        # a real document task saturates the queue. No synthetic credits.
        poison.action()
        expect(f"""SELECT state='retry' AND attempts=3 FROM uploads.dispatches
             WHERE session_id='{poison.sid}'""")
        gate(batch_consume=False)
        expect(f"""SELECT published_at IS NOT NULL FROM {IMPORT}
             WHERE {SUBJECT}='{poison.sid}' AND generation=4""")
        assert poison.db()["state"] == "retry"
        sql("UPDATE uploads.flow SET document_owner='paused',document_backlog_limit=1")
        live.action()
        live.until("accepted")
        assert (
            sql(
                "SELECT count(*) FROM contract_tasks WHERE status IN ('queued','running')"
            )
            == "1"
        )
        held.action()
        gate(batch_consume=True)
        dead = poison.until("dead")
        expect(f"""SELECT published_at IS NOT NULL FROM {IMPORT}
             WHERE {SUBJECT}='{poison.sid}' AND generation=5 AND dead""")
        after = depths()[queue]["ready"]
        assert after == before + 1 and dead["attempts"] == 4
        waiting = held.db()
        assert waiting["state"] == "queued" and not waiting["execution"]
        assert (
            sql(f"""SELECT attempts=0 AND published_at IS NULL FROM {IMPORT}
             WHERE {SUBJECT}='{held.sid}'""")
            == "t"
        )
    finally:
        fail([poison], False)
        gate(batch_consume=True)
        sql(
            f"UPDATE uploads.flow SET document_owner='go',document_backlog_limit={limit}"
        )
    live.done()
    held.done()
    poison.action("revoke")
    poison.authorize()
    poison.action("replay")
    poison.done()
    save(
        "tx-pressure",
        {
            "dead": dead,
            "waiting": waiting,
            "queue": [before, after],
            "recovered": [once(op) for op in (poison, held, live)],
        },
    )


def race(s):
    base = Op(s, "single")
    base.action()
    base.done()
    ops = [Op(s, k, lib=base.lib, cid=base.cid) for k in ("single", "batch")]
    old = call(s, "contracts/" + base.cid)["current_version_id"]
    sql("UPDATE uploads.flow SET document_owner='paused'")
    try:
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda op: op.action(), ops))
        for op in ops:
            expect(
                f"SELECT state IN ('accepted','stopped') FROM uploads.dispatches WHERE session_id='{op.sid}'"
            )
        outcomes = [x.db() for x in ops]
        assert sorted(x["session"] for x in outcomes) == ["accepted", "rejected"]
        current = call(s, "contracts/" + base.cid)
        assert (
            current["current_version_id"] == old and current["latest_version_no"] == 2
        )
    finally:
        sql("UPDATE uploads.flow SET document_owner='go'")
    for op, out in zip(ops, outcomes, strict=True):
        if out["receipt"]:
            op.done()
        else:
            mq([op.envelope()])
    c = counts(base.lib)
    assert (
        c["contracts"] == 1
        and c["versions"] == c["events"] == c["tasks"] == c["ready"] == c["audits"] == 2
    )
    save("tx-race", {"outcomes": outcomes, "counts": c})


if __name__ == "__main__":
    client = token("writer")
    for test in [verify_trace, rollback, exhausted, pressure, race]:
        test(client)
        print(test.__name__, "passed", flush=True)
