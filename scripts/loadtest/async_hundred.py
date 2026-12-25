"""Use only the prior lab's public synthetic fixture bytes. Every ID, baseline,
authorization, test result and object belongs to the current isolated project.
"""

import sys
import time
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from async_client import bulk, enqueue
from audit import check as sources
from audit import events, fix
from batch import backoff, check, confirm, manifest, read, write
from lab import LAB, fresh_library, query
from measure import Monitor, snapshot
from probe import create, key, spec, token, wait
from report import verified_rows
from single import stage, submit


def baseline(s, source, folder):
    cases = read(source, "expected")
    lib = fresh_library()
    for i, row in enumerate(cases, 1):
        file = row["filename"]
        assert file == f"case-{i}." + (
            "docx" if row["category"] in ("reject", "docx") else "pdf"
        )
        data = (source / file).read_bytes()
        assert sha256(data).hexdigest() == row["sha256"] and len(data) == row["size"]
        (folder / file).write_bytes(data)
        if row["initial"]:
            cid = create(s, lib)
            name = f"baseline-{i}.pdf"
            data = (source / name).read_bytes()
            (folder / name).write_bytes(data)
            old = submit(s, stage(s, spec(lib, cid, data, "base.pdf"), data))
            row.update(contract_id=cid, old=old["version_id"], old_task=old["task_id"])
        else:
            row["number"] = folder.name + "-" + row["row_key"]
    write(folder, "expected", cases)
    write(folder, "request", {"payload": manifest(lib, cases), "headers": key()})
    for row in reversed(cases):
        if row["initial"]:
            assert wait(s, row["contract_id"], row["old"])["state"] == "ready"
    print("baseline 37 ready", flush=True)


def durations(folder):
    ids = ",".join("'" + str(UUID(v["upload"])) + "'" for v in read(folder, "verified"))
    timings = query(f"""SELECT i.row_key, u.id, u.accepted_at, v.number, t.attempts, v.reviewed_at,
       extract(epoch from (p.finished_at-p.started_at)) as parse_seconds,
       extract(epoch from (x.finished_at-x.started_at)) as index_seconds,
       extract(epoch from (x.finished_at-u.accepted_at)) as ready_seconds,
       extract(epoch from (p.started_at-u.accepted_at)) as queue_seconds,
       extract(epoch from (v.reviewed_at-p.finished_at)) as review_seconds
       FROM uploads.sessions u JOIN uploads.items i ON i.session_id=u.id
       JOIN contract_tasks t ON t.id=(u.receipt->>'task_id')::uuid
       JOIN contract_versions v ON v.id=t.version_id
       JOIN contract_stage_runs p ON p.task_id=t.id AND p.stage='parse' AND p.status='succeeded'
       JOIN contract_stage_runs x ON x.task_id=t.id AND x.stage='index' AND x.status='succeeded'
       WHERE u.id IN ({ids}) AND NOT (u.receipt->>'reused')::boolean ORDER BY i.row_key""")
    assert len(timings) == 90, len(timings)
    write(folder, "durations", timings)


def send(s, folder):
    request = read(folder, "request")
    snapshot(folder, "initial")
    start = time.time()
    path, b = confirm(s, request["payload"], request["headers"])
    write(folder, "batch", {"path": path, "start": start, "streams": 1, "commits": 1})
    trace = []
    with Monitor(folder):
        for row in b["items"]:
            results = []
            data = (folder / row["spec"]["filename"]).read_bytes()
            url = "uploads/" + row["upload_id"] + "/content"
            res = backoff(s, url, "PUT", results, trace=trace, data=data)
            assert res.status_code == 200, (url, res.status_code)
        bp, payload = bulk(s, b)
        assert path == bp
        decision = enqueue(s, bp, payload)
        assert all(x["registration"] == "queued" for x in decision["items"])
        write(
            folder,
            "dispatch",
            {"body": payload, "result": decision, "client_end": time.time()},
        )
        write(folder, "transfers", trace)
        print(
            "one batch",
            len(decision["items"]),
            "queued in",
            time.time() - start,
            "429",
            sum(x["status"] == 429 for x in trace),
            flush=True,
        )
    check(s, folder)


def reconcile(folder, shared):
    b = UUID(read(folder, "after")["id"])
    origin = "public.outbox_events" if shared else "uploads.outbox"
    data = query(f"""SELECT d.session_id,d.kind,d.event_id,d.state,d.execution,d.generation,o.attempts,
      o.published_at,o.available_at<=o.published_at AS on_time,d.queued_at,d.claimed_at,d.finished_at
      FROM uploads.dispatches d JOIN {origin} o ON o.event_id=d.event_id
      WHERE d.batch='{b}' AND d.item_revision=1 ORDER BY d.session_id""")
    assert len({r["event_id"] for r in data}) == len(data) == 100
    assert sum(x["state"] == "accepted" for x in data) == 95
    assert all(
        r["generation"] == r["execution"] == 1
        and r["kind"] == "batch"
        and r["published_at"]
        and r["on_time"]
        for r in data
    )
    write(folder, "imports", data)
    print("100 distinct import events and generations verified", flush=True)


def fixed_digest(folder):
    # Match the retained Windows baseline byte-for-byte, including line endings.
    with (
        (folder / "row-check-crlf.csv").open(
            "x", encoding="utf8", newline="\r\n"
        ) as file,
        redirect_stdout(file),
    ):
        verified_rows(folder)
    digest = sha256((folder / "row-check-crlf.csv").read_bytes()).hexdigest()
    print("row-check-crlf.csv", digest)
    assert digest == "54d3a757bdec386886322403d6c65e7dfa602877584d4d7d2f36b10a43c8967f"


def main():
    source = Path(sys.argv[1]).resolve()
    assert source.name.startswith("hundred-") and source.parent.name == "go-reg-lab"
    s = token("writer")
    folder = LAB / ("hundred-" + str(time.time_ns()))
    folder.mkdir()
    print(folder.name, flush=True)
    baseline(s, source, folder)
    send(s, folder)
    reconcile(folder, "--shared" in sys.argv)
    durations(folder)
    sources(s, folder)
    events(folder, shared="--shared" in sys.argv)
    fix(s, folder)
    fixed_digest(folder)


if __name__ == "__main__":
    main()
