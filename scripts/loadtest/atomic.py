"""Inject failures in the disposable PostgreSQL, never in production handlers."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from lab import query, run, sql
from probe import WEB, call, create, document, save, spec, token, wait
from single import stage, submit, verify

WRITES = [
    "contract_versions",
    "contract_tasks",
    "contract_outbox",
    "contract_audit",
    "sessions",
]
TABLES = {
    name: ("public." if name != "sessions" else "uploads.") + name
    for name in WRITES + ["contracts"]
}


def inject(name="off"):
    assert name in [*TABLES, "off", "delay", "trace"]
    sql(f"UPDATE uploads.lab_fault SET target='{name}'")


def triggers(enable):
    pieces = ["BEGIN;"]
    if enable:
        pieces.append("""
        CREATE TABLE IF NOT EXISTS uploads.lab_fault(target text);
        INSERT INTO uploads.lab_fault SELECT 'off' WHERE NOT EXISTS(SELECT 1 FROM uploads.lab_fault);
        UPDATE uploads.lab_fault SET target='off';
        CREATE TABLE IF NOT EXISTS uploads.lab_trace(task text, tx bigint, pid integer, event text, stamp timestamptz);
        CREATE OR REPLACE FUNCTION uploads.lab_record() RETURNS TRIGGER LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE target_table text;
        BEGIN
        IF session_user!='upload_app' THEN RETURN NEW; END IF;
        IF TG_TABLE_NAME='sessions' THEN
            IF NEW.state!='accepted' THEN RETURN NEW; END IF;
        END IF;
        SELECT target INTO STRICT target_table FROM uploads.lab_fault;
        IF target_table=TG_TABLE_NAME THEN RAISE EXCEPTION 'lab rollback'; END IF;
        IF target_table='delay' AND TG_TABLE_NAME='contract_tasks' THEN PERFORM pg_sleep(9); END IF;
        IF target_table='trace' THEN
          INSERT INTO uploads.lab_trace VALUES(TG_TABLE_NAME,txid_current(),pg_backend_pid(),TG_OP,clock_timestamp());
        END IF;
        RETURN NEW;
        END $$;
        """)
    for name, table in TABLES.items():
        pieces.append(f"DROP TRIGGER IF EXISTS lab_record ON {table};")
        if enable:
            mode = (
                "UPDATE"
                if name == "sessions"
                else "INSERT OR UPDATE"
                if name == "contracts"
                else "INSERT"
            )
            pieces.append(
                f"CREATE TRIGGER lab_record AFTER {mode} ON {table} FOR EACH ROW EXECUTE FUNCTION uploads.lab_record();"
            )
    pieces.append("COMMIT;")
    sql("\n".join(pieces))


def tally(cid, uid):
    return query(f"""SELECT c.latest_version_no AS latest,c.current_version_no AS published,
      (SELECT count(*) FROM contract_versions v WHERE v.contract_id=c.id) AS versions,
      (SELECT count(*) FROM contract_tasks t JOIN contract_versions v ON t.version_id=v.id WHERE v.contract_id=c.id) AS tasks,
      (SELECT count(*) FROM uploads.document_events o JOIN contract_tasks t ON o.task_id=t.id JOIN contract_versions v ON t.version_id=v.id WHERE v.contract_id=c.id) AS events,
      (SELECT count(*) FROM contract_audit a WHERE a.contract_id=c.id AND a.action='contract.version_uploaded') AS audits,
      (SELECT count(*) FROM uploads.sessions s WHERE s.id='{UUID(uid)}' AND (s.state='accepted' OR s.receipt IS NOT NULL OR s.accepted_at IS NOT NULL)) AS accepted
       FROM contracts c WHERE c.id='{UUID(cid)}'""")[0]


def rollback(s, lib):
    data = document("atomic")
    cid = create(s, lib)
    obj = spec(lib, cid, data)
    obj["target"]["fields"] = {
        "amount": "12.34",
        "currency": "CNY",
        "party_b": "示例供应商",
        "signed_on": "2025-03-16",
    }
    path = stage(s, obj, data)
    uid = path.split("/")[1]
    report = {}
    for fault in WRITES:
        inject(fault)
        call(s, path + "/submit", "POST", status=(503,))
        state = call(s, path)
        assert state["state"] == "staged" and not state.get("receipt"), state["state"]
        result = tally(cid, uid)
        assert set(result.values()) == {0}, result
        report[fault] = result
        print("rollback", fault, flush=True)
    assert (
        sql(
            f"SELECT count(*) FROM uploads.candidates WHERE session_id='{UUID(uid)}' AND verified IS NOT NULL"
        )
        == "1"
    )
    inject("trace")
    with ThreadPoolExecutor(5) as pool:
        replies = list(
            pool.map(
                lambda _: (
                    s.post(WEB + "/api/" + path + "/submit", timeout=60).status_code
                ),
                range(5),
            )
        )
    assert 202 in replies and set(replies) <= {202, 409, 429}, replies
    record = submit(s, path)
    inject()
    assert record["number"] == 1 and not record["reused"]
    result = tally(cid, uid)
    assert result.pop("published") == 0 and set(result.values()) == {1}, result
    events = query("""SELECT task,event,tx,pid FROM uploads.lab_trace
       WHERE tx=(SELECT max(tx) FROM uploads.lab_trace) ORDER BY stamp""")
    assert [e["task"] for e in events] == ["contracts", *WRITES], events
    assert len({(e["tx"], e["pid"]) for e in events}) == 1
    sql_result = query(f"""SELECT v.state,t.status,t.stage,t.attempts,t.attempt_limit,o.kind,o.published_at,
      v.amount::text,v.currency,v.signed_on::text,v.field_evidence,c.current_version_id,
      char_length(u.fingerprint) AS digest_size,u.formal_version IS NOT NULL AS pinned
      FROM uploads.sessions u JOIN contract_versions v ON v.id=(u.receipt->>'version_id')::uuid
      JOIN contracts c ON c.id=v.contract_id JOIN contract_tasks t ON v.id=t.version_id
      JOIN uploads.document_events o ON o.task_id=t.id WHERE u.id='{UUID(uid)}'""")
    assert sql_result == [
        {
            "state": "pending",
            "status": "queued",
            "stage": "parse",
            "attempts": 0,
            "attempt_limit": 3,
            "kind": "index",
            "published_at": None,
            "amount": "12.34",
            "currency": "CNY",
            "signed_on": "2025-03-16",
            "field_evidence": {},
            "current_version_id": None,
            "digest_size": 64,
            "pinned": True,
        }
    ], sql_result
    save(
        "atomic",
        {
            "rollbacks": report,
            "events": events,
            "race": replies,
            "record": record,
            "initial": sql_result,
        },
    )
    return record, data


def stale_generation(s, lib):
    data = document("delayed proof")
    cid = create(s, lib)
    path = stage(s, spec(lib, cid, data), data)
    uid = str(UUID(path.split("/")[1]))
    # Inject an authentic storage proof tagged with an obsolete attempt.
    sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_old_proof() RETURNS TRIGGER LANGUAGE plpgsql AS $$
         BEGIN NEW.attempt=NEW.attempt-1; RETURN NEW; END $$;
         CREATE TRIGGER lab_old_proof BEFORE UPDATE OF verified ON uploads.candidates
         FOR EACH ROW WHEN (NEW.verified IS NOT NULL AND NEW.session_id='{uid}')
         EXECUTE FUNCTION uploads.lab_old_proof()""")
    try:
        call(s, path + "/submit", "POST", status=(503,))
        assert set(tally(cid, uid).values()) == {0}
        assert call(s, path)["state"] == "staged"
        before = query(
            f"SELECT attempt,formal_version FROM uploads.candidates WHERE session_id='{uid}'"
        )[0]
    finally:
        sql("DROP TRIGGER IF EXISTS lab_old_proof ON uploads.candidates")
    r = submit(s, path)
    wait(s, cid, r["version_id"])
    verify(s, r, data)
    after = query(
        f"SELECT attempt,formal_version FROM uploads.candidates WHERE session_id='{uid}'"
    )[0]
    assert (
        before["attempt"] < after["attempt"]
        and before["formal_version"] == after["formal_version"]
    )
    assert set(tally(cid, uid).values()) == {1}
    save("generation", {"before": before, "after": after, "record": r})
    print("stale proof blocked, original key and object verified again")


if __name__ == "__main__":
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    run(["stop", "outbox-relay"])
    try:
        triggers(True)
        rec, data = rollback(s, lib)
    finally:
        triggers(False)
        run(["start", "outbox-relay"])
    wait(s, rec["contract_id"], rec["version_id"])
    verify(s, rec, data)
    print("all five rollbacks, one transaction, task published")
    stale_generation(s, lib)
