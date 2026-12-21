"""Exercise the two independent source cutovers in the private 5B lab."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from async_checks import idle
from async_drill import Op, control, depths, expect, gate, mq, once
from lab import query, run, sql
from probe import save, token

SETUP = """
import json, sys
from uuid import UUID
from sqlalchemy import text
from backend.app.core.config import database_url, storage_root
from backend.app.db.session import create_database_engine, create_session_factory
from backend.app.workers.outbox import backlog, installed, pending
from backend.app.workers.worker import DocumentWorker
factory = create_session_factory(create_database_engine(database_url()))
ids = json.load(sys.stdin)
"""

METRICS = (
    SETUP
    + """
from backend.app.main import TaskMetrics
with factory() as session:
    assert installed(session)
    for task in ids:
        assert pending(session, UUID(task))
    counts = [tuple(row[:4]) for row in backlog(session)]
samples = {m.name: m.samples for m in TaskMetrics(factory).collect()}
due = sum(n for _,k,s,n in counts if k=="document" and s in ("due","leased","expired"))
assert samples["contract_outbox_due"][0].value == due
assert sorted(counts) == sorted((s.labels['source'],s.labels['kind'],s.labels['state'],s.value)
                               for s in samples['contract_event_backlog'])
ages = samples["contract_event_oldest_seconds"]
assert all(r.value>=0 for r in ages)
assert len(ages)==sum(state in ("due","leased","expired") for _,_,state,_ in counts)
print(json.dumps({"due":due,"backlog":sorted(counts),"age":[[s.labels,s.value] for s in ages]}))
"""
)

RECOVER = (
    SETUP
    + """
worker = DocumentWorker(factory, storage_root(), retry_delay_seconds=1)
for task in ids:
    assert worker._claim(UUID(task))
    with factory.begin() as s:
        s.execute(text("UPDATE contract_tasks SET lease_until=now()-interval '1 second' WHERE id=:id"),
                  {"id": UUID(task)})
assert worker.recover_expired() == len(ids) and worker.recover_expired() == 0
with factory() as s:
    for task in ids:
        assert pending(s,UUID(task))
        assert s.scalar(text("SELECT count(*) FROM uploads.document_events WHERE task_id=:id"),
                        {"id":UUID(task)}) == 1
print(json.dumps({"expired_with_pending":ids}))
"""
)


def python_probe(code, ids):
    return json.loads(
        run(
            ["exec", "-T", "api", "python", "-c", code],
            stdin=json.dumps(ids),
            capture=True,
        )
    )


def owner(name):
    assert name in ("go", "paused")
    sql(f"UPDATE uploads.flow SET document_owner='{name}'")


def transition(which, target, history):
    assert which in ("import", "document") and target in ("legacy", "paused", "shared")
    start = time.monotonic()
    report = run(["destination", which, target], capture=True)
    history.append(
        {
            "source": which,
            "target": target,
            "elapsed": time.monotonic() - start,
            "inventory": report,
        }
    )
    assert sql("SELECT " + which + "_writer FROM uploads.event_sources") == target


def reject(statement, state, role=None):
    assert role in (
        None,
        "upload_front",
        "upload_worker",
        "upload_document_writer",
        "upload_relay",
    )
    as_role = f"SET LOCAL ROLE {role};" if role else ""
    # An unexpected SQLSTATE or a successful execution fails the probe.
    sql(f"""BEGIN; {as_role} DO $$
    BEGIN
       {statement};
       RAISE EXCEPTION 'unexpectedly allowed' USING ERRCODE='XX000';
    EXCEPTION WHEN SQLSTATE '{state}' THEN NULL;
    END $$; ROLLBACK;""")


def task_id(op):
    return str(
        UUID(
            sql(f"SELECT receipt->>'task_id' FROM uploads.sessions WHERE id='{op.sid}'")
        )
    )


def history_digest(cutoff):
    return sql(f"""SELECT count(*),md5(string_agg(concat(id,stamp),',' ORDER BY id)) FROM (
     SELECT event_id AS id,published_at AS stamp FROM uploads.import_events WHERE published_at<'{cutoff}'
     UNION ALL SELECT id,published_at FROM uploads.document_events WHERE published_at<'{cutoff}') h""")


def source_rows(ops):
    sessions = ",".join(f"'{op.sid}'" for op in ops)
    return query(f"""SELECT s.id,i.shared AS new_import,i.generation,i.event_id,i.attempts,
        i.available_at,i.published_at,i.published_at>=i.available_at AS on_time,
        o.shared AS new_doc,o.id AS doc,o.task_id,o.available_at AS doc_due,
        o.published_at AS doc_sent,o.published_at>=o.available_at AS doc_on_time
        FROM uploads.sessions s JOIN uploads.import_events i ON s.id=i.session_id
        LEFT JOIN uploads.document_events o ON o.task_id=(s.receipt->>'task_id')::uuid
        WHERE s.id IN ({sessions}) ORDER BY s.id""")


def illegal(old, old_task):
    eid = old.db()["event_id"]
    base = "INSERT INTO public.outbox_events(event_id,event_type,tenant,subject_type,subject_id,available_at"
    bogus = (
        base
        + ",document_kind) VALUES(gen_random_uuid(),'document',gen_random_uuid(),'task',gen_random_uuid(),now(),'contract.arbitrary')"
    )
    reject(bogus, "23514")
    reject(
        base
        + ") VALUES(gen_random_uuid(),'batch',gen_random_uuid(),'upload',gen_random_uuid(),now())",
        "23514",
    )
    reject(
        base
        + f",generation,dead) VALUES('{eid}','single',gen_random_uuid(),'upload',gen_random_uuid(),now(),1,false)",
        "23505",
    )
    reject(
        base
        + f",generation,dead) VALUES(gen_random_uuid(),'single',gen_random_uuid(),'upload','{old.sid}',now(),1,false)",
        "23505",
    )
    reject(
        f"INSERT INTO contract_outbox(id,task_id,kind,available_at) VALUES(gen_random_uuid(),'{old_task}','index',now())",
        "55000",
    )
    reject(
        f"INSERT INTO uploads.outbox SELECT * FROM uploads.outbox WHERE event_id='{eid}'",
        "55000",
    )
    for role in (
        "upload_front",
        "upload_worker",
        "upload_document_writer",
        "upload_relay",
    ):
        reject(bogus, "42501", role)
        reject(
            "UPDATE public.outbox_events SET subject_id=gen_random_uuid()",
            "42501",
            role,
        )
    reject(
        f"PERFORM uploads.enqueue_initial(gen_random_uuid(),'{old_task}')",
        "42501",
        "upload_worker",
    )
    reject(
        f"PERFORM uploads.enqueue_document(gen_random_uuid(),'{old_task}','index',now())",
        "42501",
        "upload_front",
    )
    reject(
        f"PERFORM uploads.enqueue_import('{eid}','{old.sid}',1)",
        "P0002",
        "upload_front",
    )
    reject("UPDATE uploads.writer SET mode='go'", "P0001")
    bad = [str(uuid4()), str(uuid4())]
    sql(
        base
        + f""",schema_version,generation,dead) VALUES
       ('{bad[0]}','future',gen_random_uuid(),'upload',gen_random_uuid(),now(),1,NULL,NULL),
       ('{bad[1]}','single',gen_random_uuid(),'upload',gen_random_uuid(),now(),2,1,false)"""
    )
    expect(f"""SELECT count(*)=2 FROM public.outbox_events WHERE event_id IN ('{bad[0]}','{bad[1]}')
        AND isolated_at IS NOT NULL AND published_at IS NULL AND lease_until IS NULL
        AND attempts=0 AND last_error='invalid_event'""")
    return bad


def hold(groups, document, shared):
    # Install a future row and leave an actual confirmed delivery unmarked
    # *before* the writer moves away. Neither timestamp may change at cutover.
    tasks = task_id(document)
    source = "public.outbox_events" if shared else "uploads.outbox"
    docs, key = (
        ("public.outbox_events", "subject_id")
        if shared
        else ("contract_outbox", "task_id")
    )
    delay = 90 if shared else 120
    event = groups[2].envelope()
    future = groups[1].db()["event_id"]
    sql(f"""BEGIN;
       UPDATE {source} SET available_at=now()+interval '{delay} seconds' WHERE event_id='{future}';
       UPDATE {docs} SET available_at=now()+interval '{delay} seconds' WHERE {key}='{tasks}';
       UPDATE {source} SET attempts=1,claim=1,lease_until=now()+interval '{delay - 15} seconds'
       WHERE event_id='{event["id"]}'; COMMIT""")
    depth = mq([event])[0]
    assert depth["consumers"] == 0
    return {
        "unknown": event["id"],
        "queue": depth,
        "before": source_rows([document, *groups]),
    }


def pause_during_write(task, change):
    # A service account writes a real event and rolls back. Switching must
    # wait for its selector lock. The event must never become visible.
    eid = uuid4()
    marker = f"lab-gate-{eid}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        active = pool.submit(
            sql,
            f"""BEGIN;SET LOCAL ROLE upload_document_writer;
            SET LOCAL application_name='{marker}';
            SELECT uploads.enqueue_document('{eid}','{task}','index',now());
            SELECT pg_sleep(5);ROLLBACK""",
        )
        expect(
            f"SELECT EXISTS(SELECT FROM pg_stat_activity WHERE application_name='{marker}' AND wait_event='PgSleep')",
            7,
        )
        start = time.monotonic()
        change("document", "paused")
        elapsed = time.monotonic() - start
        active.result()
    assert (
        elapsed >= 1
        and sql(f"SELECT count(*) FROM uploads.document_events WHERE id='{eid}'") == "0"
    )
    return elapsed


def main():
    idle(False)
    assert all(d["ready"] == 0 for q, d in depths().items() if not q.endswith(".dead"))
    assert (
        sql("SELECT count(*) FROM uploads.event_backlog WHERE state<>'isolated'") == "0"
    )
    s = token("writer")
    report = {"switches": []}
    ops = []
    expected = {}

    def change(src, target):
        transition(src, target, report["switches"])

    def submit(kind, new_import, new_doc, staged=None):
        op = staged or Op(s, kind)
        op.action()
        ops.append(op)
        expected[op.sid] = (new_import, new_doc)
        if kind == "single":
            op.until("accepted")
        return op

    def switch_documents(target):
        control("upload-relay", "stop")
        try:
            change("document", "paused")
            owner("go")
            change("document", target)
        finally:
            owner("paused")
            control("upload-relay", "start")

    cutoff = sql("SELECT clock_timestamp()")
    prior = history_digest(cutoff)
    try:
        gate(batch_publish=False, batch_consume=False)
        owner("paused")
        old_docs = [submit("single", False, False) for _ in range(2)]
        old_batch = [submit("batch", False, True) for _ in range(3)]
        report["old"] = hold(old_batch, old_docs[1], False)
        retry = Op(s, "single")
        reject("UPDATE uploads.event_sources SET import_writer='shared'", "P0001")
        change("import", "paused")
        retry.action(status=(503,))
        assert (
            sql(
                f"SELECT count(*) FROM uploads.dispatches WHERE session_id='{retry.sid}'"
            )
            == "0"
        )
        change("import", "shared")
        submit("single", True, False, retry)
        switch_documents("shared")
        new_docs = [submit("single", True, True) for _ in range(2)]
        new_batch = [submit("batch", True, True) for _ in range(3)]
        report["new"] = hold(new_batch, new_docs[1], True)
        report["isolated"] = illegal(old_docs[0], task_id(old_docs[0]))
        # Roll back each writer independently while both stores have work.
        change("import", "paused")
        change("import", "legacy")
        submit("single", False, True)
        change("import", "paused")
        change("import", "shared")
        report["selector_wait"] = pause_during_write(task_id(new_docs[0]), change)
        change("document", "legacy")
        reject("UPDATE uploads.flow SET document_owner='python'", "P0001")
        submit("single", True, False)
        switch_documents("shared")
        print(
            "independent switches, stale writers, unsupported messages and role boundaries verified",
            flush=True,
        )
        before = source_rows(ops)
        assert len(before) == len(ops)
        for row in before:
            assert row["new_import"] == expected[row["id"]][0]
        held = [task_id(op) for op in (old_docs[1], new_docs[1])]
        report["recovery"] = python_probe(RECOVER, held)
        unknown = [report[group]["unknown"] for group in ("old", "new")]
        for group in ("old", "new"):
            for original in report[group]["before"]:
                assert original in before, original
        report["metrics"] = python_probe(
            METRICS, [row["task_id"] for row in before if row["task_id"]]
        )
        stats = report["metrics"]["backlog"]
        for origin in ("uploads.outbox", "outbox_events"):
            for state in ("leased", "due", "delayed"):
                assert [origin, "batch", state, 1] in stats, stats
        for origin in ("contract_outbox", "outbox_events"):
            assert [origin, "document", "delayed", 1] in stats, stats
        assert report["metrics"]["due"] == len([r for r in before if r["task_id"]]) - 2
        report["held"] = source_rows(ops)
        t = time.monotonic()
        owner("go")
        gate(batch_publish=True, batch_consume=True)
        expect(
            "SELECT NOT EXISTS (SELECT FROM uploads.event_backlog WHERE state<>'isolated')",
            155,
        )
        for op in ops:
            op.done()
        report["drain_seconds"] = time.monotonic() - t
        report["final"] = source_rows(ops)
        assert len(report["final"]) == len(ops)
        for first, last in zip(report["held"], report["final"], strict=True):
            assert (last["new_import"], last["new_doc"]) == expected[last["id"]]
            assert last["generation"] == 1 and last["on_time"] and last["doc_on_time"]
            assert last["attempts"] == (2 if last["event_id"] in unknown else 1), last
            for key in (
                "id",
                "event_id",
                "available_at",
                "doc",
                "doc_due",
                "published_at",
            ):
                assert first[key] is None or first[key] == last[key], (first, last)
        assert prior == history_digest(cutoff)
        report["prior"] = prior
        report["side_effects"] = [once(op) for op in ops]
        report["queues"] = depths()
        assert all(
            d["ready"] == 0
            for q, d in report["queues"].items()
            if not q.endswith(".dead")
        )
        report["post"] = python_probe(METRICS, [])
        print(
            "coexistence, delayed delivery, lost confirms, no duplicate compensations",
            len(ops),
            "drained in",
            round(report["drain_seconds"], 2),
            "seconds",
        )
    finally:
        save("shared-handoff", report)
        owner("go")
        gate(batch_publish=True, batch_consume=True)
    idle(True)


if __name__ == "__main__":
    main()
