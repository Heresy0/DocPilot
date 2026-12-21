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
from batch import backoff, check, confirm, read, write
from contrast import baseline, durations
from lab import LAB, query
from measure import Monitor, snapshot
from probe import token
from report import verified_rows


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
