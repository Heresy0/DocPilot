"""Drive each Python producer against shared events and real AMQP deliveries."""

import json
import time
from collections import Counter
from uuid import UUID

from async_checks import idle
from async_drill import Op, control, depths, expect
from lab import query, run, sql
from probe import call, save, token
from shared_handoff import METRICS, SETUP, owner, python_probe, task_id, transition

SIMULATE = (
    SETUP
    + """
import os, pika
from backend.app.documents.ingest import RejectedDocument
from backend.app.workers.broker import _connect
def transient(path):
    raise TimeoutError()
def permanent(path):
    raise RejectedDocument("synthetic rejection")
def worker(role="parse",parser=None):
    return DocumentWorker(factory,storage_root(),role=role,parser=parser,retry_delay_seconds=30)
def exercise(task,which):
    uid=UUID(task)
    if which=="handoff":
        assert worker().run(uid)=="handoff"
    elif which=="delay":
        assert worker(parser=transient).run(uid)=="queued"
    elif which=="failed":
        assert worker(parser=permanent).run(uid)=="failed"
    elif which=="expired":
        w=worker()
        assert w._claim(uid)
        with factory.begin() as session:
            session.execute(text("UPDATE contract_tasks SET lease_until=now()-interval '1 second' WHERE id=:id"),{"id":uid})
        assert w.recover_expired()==1 and w.recover_expired()==0
    else:
        assert which=="reroute"
        w=worker(role="index")
        assert w.run(uid)==w.run(uid)=="rerouted"
    with factory() as session:
        assert pending(session,uid)==(which!="failed")
        assert session.scalar(text("SELECT count(*) FROM uploads.document_events WHERE task_id=:id"),
                              {"id":uid})==2
seen={}
with _connect(pika,os.environ["CONTRACT_AMQP_URL"]) as c:
    ch=c.channel()
    q="contract.documents"
    state=ch.queue_declare(queue=q,passive=True).method
    assert state.consumer_count==0 and state.message_count==len(ids)
    for i in ids:
        method,props,body=ch.basic_get(queue=q,auto_ack=False)
        msg=json.loads(body)
        task=msg["task_id"]
        assert task not in seen and msg=={"task_id":task,"kind":"index"}
        assert props.message_id==ids[task]["id"] and props.delivery_mode==2
        seen[task]=ids[task]["case"]
        exercise(task,seen[task])
        ch.basic_ack(method.delivery_tag)
print(json.dumps(seen))
"""
)


def events(tasks):
    ids = ",".join(f"'{UUID(task)}'" for task in tasks)
    return query(f"""SELECT o.task_id,o.kind,o.id,o.shared,o.available_at,o.published_at,
      o.published_at>=o.available_at AS on_time,t.status,t.stage,t.attempts,
      v.tenant_id=ev.tenant AS same_tenant
      FROM uploads.document_events o
      JOIN contract_tasks t ON t.id=o.task_id JOIN contract_versions v ON t.version_id=v.id
      JOIN public.outbox_events ev ON ev.event_id=o.id
      WHERE task_id IN ({ids}) ORDER BY o.task_id,ev.created_at""")


def operate(ids):
    result = run(
        [
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--entrypoint",
            "python",
            "document-worker",
            "-c",
            SIMULATE,
        ],
        stdin=json.dumps(ids),
        capture=True,
    )
    return json.loads(result)


def main():
    idle(True)
    assert (
        sql("SELECT count(*) FROM uploads.event_backlog WHERE state<>'isolated'") == "0"
    )
    assert (
        sql("SELECT count(*) FROM contract_tasks WHERE status IN ('queued','running')")
        == "0"
    )
    client = token("writer")
    cases = ("handoff", "delay", "failed", "expired", "reroute")
    ops = {case: Op(client, "single") for case in cases}
    report = {"before": depths(), "switches": []}
    assert report["before"]["contract.documents"]["ready"] == 0
    control("document-worker", "stop")
    try:
        for op in ops.values():
            op.action()
        for op in ops.values():
            op.until("accepted")
        tasks = {task_id(op): case for case, op in ops.items()}
        expect(
            "SELECT NOT EXISTS(SELECT FROM uploads.document_events WHERE published_at IS NULL)"
        )
        owner("paused")
        report["initial"] = events(tasks)
        assert len(report["initial"]) == len(tasks) == 5
        ids = {
            e["task_id"]: {"case": tasks[e["task_id"]], "id": e["id"]}
            for e in report["initial"]
        }
        report["seen"] = operate(ids)
        assert report["seen"] == tasks
        assert len(events(tasks)) == 10
        failed = next(k for k, v in tasks.items() if v == "failed")
        # Pause document writes around an authenticated HTTP retry. Failure to
        # create the event must not commit the status, audit or a second copy.
        path = f"contract-tasks/{failed}/retry"
        transition("document", "paused", report["switches"])
        try:
            call(client, path, "POST", (503,))
            assert (
                sql(f"SELECT status FROM contract_tasks WHERE id='{failed}'")
                == "failed"
            )
            assert len(events(tasks)) == 10
            assert (
                sql(f"""SELECT count(*) FROM contract_audit a JOIN contract_tasks t ON a.version_id=t.version_id
                     WHERE t.id='{failed}' AND a.action='contract.task_retried'""")
                == "0"
            )
        finally:
            control("upload-relay", "stop")
            try:
                owner("go")
                transition("document", "shared", report["switches"])
            finally:
                owner("paused")
                control("upload-relay", "start")
        call(client, path, "POST", (202,))
        call(client, path, "POST", (409,))
        report["waiting"] = events(tasks)
        report["metrics"] = python_probe(METRICS, list(tasks))
        assert report["metrics"]["due"] == 4, report["metrics"]
        assert ["outbox_events", "document", "delayed", 2] in report["metrics"][
            "backlog"
        ]
        begin = time.monotonic()
        owner("go")
        expect(
            "SELECT NOT EXISTS(SELECT FROM uploads.document_events WHERE published_at IS NULL)",
            50,
        )
        report["drain_seconds"] = time.monotonic() - begin
    finally:
        owner("go")
        control("document-worker", "start")
        save("shared-documents-steps", report)
    for op in ops.values():
        op.done()
    report["after"] = depths()
    q = "contract.documents.dead"
    assert report["after"][q]["ready"] - report["before"][q]["ready"] == 1
    final = report["final"] = events(tasks)
    assert len(final) == len({r["id"] for r in final}) == 11
    assert all(
        r["shared"] and r["same_tenant"] and r["on_time"] and r["status"] == "succeeded"
        for r in final
    )
    assert Counter(r["task_id"] for r in final) == {
        t: 3 if t == failed else 2 for t in tasks
    }
    assert sum(r["kind"] == "failed" for r in final) == 1
    assert (
        sql(f"""SELECT count(*) FROM contract_audit a JOIN contract_tasks t ON a.version_id=t.version_id
                    WHERE t.id='{failed}' AND a.action='contract.task_retried'""")
        == "1"
    )
    save("shared-documents", report)
    print(
        "5 tasks, 11 unique events, handoff, temporary failure, permanent failure, manual retry, expired lease and reroute delivered"
    )
    idle(True)


if __name__ == "__main__":
    main()
