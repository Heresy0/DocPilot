"""Document relay cutover drill. Only addresses lab.py's disposable stack."""

import json
import subprocess
import time
from base64 import b64decode
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pika
from async_client import register
from lab import PROJECT, fresh_library, run, sql
from probe import create, document, save, spec, token, wait
from single import stage

from backend.app.workers.broker import _publish_event, document_route


def snapshot():
    return sql("""SELECT count(*),count(published_at),md5(string_agg(id::text||coalesce(published_at::text,'-'),',' ORDER BY id))
                 FROM contract_outbox""")


def compare():
    before = snapshot()
    data = run(["exec", "-T", "upload-relay", "/binlab/relay", "compare"], capture=True)
    rows = [json.loads(r) for r in data.splitlines()]
    assert before == snapshot()
    assert len([r for r in rows if r["Fixture"]]) == 5
    assert any(
        r["Eligible"] and not r["Fixture"] and r["Stage"] == "parse" for r in rows
    )
    for r in rows:
        due = not r["Published"] and datetime.fromisoformat(
            r["Due"]
        ) <= datetime.fromisoformat(r["Now"])
        assert due == r["Eligible"]
        for mode, index in (("Combined", None), ("Split", "contract.index")):
            channel = Mock()
            event = SimpleNamespace(
                task_id=UUID(r["Task"]), kind=r["Kind"], id=UUID(r["ID"])
            )
            queue = document_route(r["Stage"], "contract.documents", index)
            _publish_event(pika, channel, queue, queue + ".dead", event)
            channel.basic_publish.assert_called_once()
            packet = channel.basic_publish.call_args.kwargs
            go = r[mode]
            assert packet["properties"].message_id == go["ID"]
            assert (
                packet["properties"].delivery_mode == 2
                and packet["mandatory"]
                and packet["exchange"] == ""
            )
            assert packet["routing_key"] == go["RoutingKey"]
            assert packet["body"].encode() == b64decode(go["Body"])
    save("relay-compare", {"routes": rows, "before": before, "after": snapshot()})
    print(
        len(rows) * 2,
        "read-only comparisons, matching queue, ID, due time, body, dead route",
    )


def owner(name):
    assert name in ("paused", "python", "go")
    sql(f"UPDATE uploads.flow SET document_owner='{name}'")
    assert sql("SELECT document_owner FROM uploads.flow") == name


def trial(s, lib, to, compare_first):
    owner("paused")
    cid = create(s, lib)
    data = document("handover-" + cid)
    receipt = register(s, stage(s, spec(lib, cid, data), data))
    task = UUID(receipt["task_id"])
    q = f"SELECT published_at IS NOT NULL FROM contract_outbox WHERE task_id='{task}'"
    assert sql(q) == "f"
    if compare_first:
        compare()
    if to == "go":
        run(["stop", "--timeout", "10", "outbox-relay"])
        assert not run(["ps", "-q", "outbox-relay"], capture=True).strip()
    else:
        subprocess.run(
            [
                "docker",
                "--context",
                "desktop-linux",
                "start",
                PROJECT + "-outbox-relay-1",
            ],
            check=True,
        )
    assert sql(q) == "f"
    start = time.monotonic()
    owner(to)
    assert wait(s, cid, receipt["version_id"])["state"] == "ready"
    assert sql(q) == "t"
    return {"receipt": receipt, "owner": to, "elapsed": time.monotonic() - start}


if __name__ == "__main__":
    client = token("writer")
    library = fresh_library()
    assert sql("SELECT document_owner FROM uploads.flow") == "python"
    trials = [
        trial(client, library, name, i == 0)
        for i, name in enumerate(("go", "python", "go"))
    ]
    save("relay-handover", trials)
    print(
        "Python -> Go -> Python -> Go, three pending parse events delivered; original workers ready"
    )
