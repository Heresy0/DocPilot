"""Faults against the isolated existing document pipeline, never the 100-row library."""

import subprocess
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

from batch import current, make
from batch_faults import prepare
from lab import fresh_library, query, run, sql
from probe import call, document, save, token, wait
from single import submit, verify

# Exit at the precise point after a real RabbitMQ confirmation but before
# publish_next can record published_at or commit its transaction.
PUBLISH = """
import os, sys, pika
from backend.app.core.config import database_url
from backend.app.db.session import create_database_engine, create_session_factory
from backend.app.workers.broker import _connect,_configure_queues,_publish_event,publish_next
factory = create_session_factory(create_database_engine(database_url()))
queue = os.getenv('CONTRACT_QUEUE_NAME', 'contract.documents')
with _connect(pika, os.environ['CONTRACT_AMQP_URL']) as conn:
    ch = conn.channel()
    dead = _configure_queues(ch, queue)
    ch.confirm_delivery()
    def publish(event):
        assert str(event.task_id) == sys.argv[1]
        _publish_event(pika,ch,queue,dead,event)
        os._exit(73)
    assert publish_next(factory,publish)
"""


@contextmanager
def interrupted(service):
    assert service in {"contract-model-fixture", "outbox-relay", "rabbitmq"}
    try:
        run(["stop", "-t", "4", service])
        yield
    finally:
        run(
            [
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--wait",
                "--wait-timeout",
                "120",
                service,
            ]
        )


def row(s, lib, data, cid="", expected=1):
    item = make(1, uuid4().hex, data, cid)
    if cid:
        item["expected_version_no"] = expected
    path, up = prepare(s, lib, item, data)
    return path, up, submit(s, up)


def stats(r):
    return query(f"""SELECT t.id,t.stage,t.status,t.attempts,
      (SELECT count(*) FROM uploads.document_events o WHERE o.task_id=t.id AND o.published_at IS NULL) AS pending,
      (SELECT count(*) FROM uploads.document_events o WHERE o.task_id=t.id) AS events,
      (SELECT count(*) FROM contract_versions v WHERE v.id=t.version_id) AS versions,
      (SELECT count(*) FROM contract_tasks c WHERE c.version_id=t.version_id) AS tasks
      FROM contract_tasks t WHERE id='{UUID(r["task_id"])}'""")[0]


def done(r, status, attempts):
    for _ in range(100):
        st = stats(r)
        if st["pending"] == 0 and st["status"] == status and st["attempts"] >= attempts:
            assert st["versions"] == st["tasks"] == 1
            return st
        time.sleep(0.3)
    raise AssertionError(st)


def transport(s, lib, service):
    data = document(service)
    assert (
        sql("SELECT count(*) FROM uploads.document_events WHERE published_at IS NULL")
        == "0"
    )
    with interrupted(service):
        path, up, r = row(s, lib, data)
        assert current(s, path)["counts"] == {"processing": 1}
        before = stats(r)
        assert before["pending"] == 1 and before["attempts"] == 0
        if service == "outbox-relay":
            try:
                run(
                    [
                        "run",
                        "--rm",
                        "--no-deps",
                        "-T",
                        "outbox-relay",
                        "python",
                        "-c",
                        PUBLISH,
                        r["task_id"],
                    ]
                )
            except subprocess.CalledProcessError as exc:
                assert exc.returncode == 73, exc.returncode
            else:
                raise AssertionError("missing forced relay exit")
            assert wait(s, r["contract_id"], r["version_id"])["state"] == "ready"
            assert stats(r)["pending"] == 1
    assert wait(s, r["contract_id"], r["version_id"])["state"] == "ready"
    after = done(r, "succeeded", 1)
    assert after["attempts"] == after["events"] == 1
    verify(s, r, data)
    assert submit(s, up)["task_id"] == r["task_id"]
    assert current(s, path)["counts"] == {"ready": 1}
    print(service, before["pending"], after["pending"], after["attempts"], flush=True)
    return {"before": before, "after": after, "receipt": r}


def failure(s, path, stage):
    for _ in range(280):
        item = current(s, path)["items"][0]
        if item["state"] == "failed":
            assert (
                item["issue"] == "task_failed"
                and item["registration"] == "accepted"
                and item["document"] == "failed"
            )
            assert stats(item["receipt"])["stage"] == stage
            return item
        time.sleep(0.5)
    raise AssertionError(item["state"])


def retry(s, path, rec):
    item = call(s, path + "/items/R001/retry", "POST", json={"revision": 1})
    assert item["receipt"]["task_id"] == rec["task_id"]
    assert item["receipt"]["version_id"] == rec["version_id"]


def parser(s, lib):
    path, up, r = row(s, lib, b"%PDF-1.7\ninvalid synthetic input\n%%EOF")
    failure(s, path, "parse")
    before = done(r, "failed", 1)
    retry(s, path, r)
    failure(s, path, "parse")
    after = done(r, "failed", before["attempts"] + 1)
    assert submit(s, up)["task_id"] == r["task_id"]
    assert call(s, "contracts/" + r["contract_id"])["current_version_no"] == 0
    print("parse failed safely and same task retried", flush=True)
    return {"before": before, "after": after, "receipt": r}


def indexing(s, lib, first):
    cid = first["contract_id"]
    data = document("transient model failure")
    with interrupted("contract-model-fixture"):
        path, up, r = row(s, lib, data, cid)
        failure(s, path, "index")
        before = done(r, "failed", 3)
        assert call(s, "contracts/" + cid)["current_version_id"] == first["version_id"]
        verify(s, first, document("rabbitmq"))
    _, _, new = row(s, lib, document("new published first"), cid, 2)
    assert wait(s, cid, new["version_id"])["state"] == "ready"
    retry(s, path, r)
    assert wait(s, cid, r["version_id"])["state"] == "ready"
    after = done(r, "succeeded", 4)
    retry(s, path, r)
    assert stats(r) == after
    assert call(s, "contracts/" + cid)["current_version_id"] == new["version_id"]
    assert not submit(s, up)["current"]
    assert current(s, path)["counts"] == {"ready": 1}
    verify(s, r, data)
    print("index retry retained v3 as current", flush=True)
    return {"before": before, "after": after, "receipt": r, "newer": new}


if __name__ == "__main__":
    s = token("writer")
    lib = fresh_library()
    report = {}
    for service in ("rabbitmq", "outbox-relay"):
        report[service] = transport(s, lib, service)
    report["parse"] = parser(s, lib)
    report["index"] = indexing(s, lib, report["rabbitmq"]["receipt"])
    save("downstream", report)
