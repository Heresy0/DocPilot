"""Fixed-rate asynchronous upload comparison for the dedicated synthetic lab.

Keep every observation, including failed requests. A 202 is only a dispatch.
Measure the registration transaction via track_commit_timestamp on the primary.
"""

import argparse
import json
import math
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import requests
from async_client import bulk, enqueue
from async_drill import gate
from batch import backoff, confirm, make, manifest, write
from lab import LAB, PROJECT, fresh_library, query, sql
from measure import DOCKER, Monitor
from probe import create, key, spec, token, wait
from single import stage, submit


@contextmanager
def clock():
    """Use the smallest round trip of five bracketing samples per operation.
    The project and endpoint are fixed. No connection configuration on the host.
    """
    p = subprocess.Popen(
        [
            *DOCKER,
            "exec",
            "-i",
            PROJECT + "-postgres-1",
            "psql",
            "-U",
            "contracts",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )

    def calibrate():
        pairs = []
        for _ in range(5):
            a = time.time_ns()
            p.stdin.write("SELECT extract(epoch FROM clock_timestamp());\n")
            p.stdin.flush()
            t = float(p.stdout.readline())
            b = time.time_ns()
            pairs.append({"rtt": (b - a) / 1e9, "offset": t - (a + b) / 2e9})
        return min(pairs, key=lambda x: x["rtt"])

    try:
        calibrate()
        yield calibrate
    finally:
        p.stdin.close()
        p.wait(10)


def percentiles(data):
    values = sorted(x for x in data if x is not None)
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        **{
            f"p{n}": round(values[math.ceil(len(values) * n / 100) - 1] * 1000, 3)
            for n in (50, 95, 99)
        },
        "max": round(values[-1] * 1000, 3),
    }


def interactive(s, scope, cid, rec, data, target, i, lag, calibrate):
    for name, path, args in [
        ("list", "contracts?limit=20", {}),
        (
            "search",
            "contracts/full-text",
            {"json": {"question": "付款", "contract_ids": [cid]}},
        ),
        (
            "compare",
            "contracts/compare",
            {"json": {"question": "比较付款期限和违约责任", "contract_ids": [cid]}},
        ),
        (
            "reuse" if target == cid else "new",
            "uploads",
            {
                "headers": key(),
                "json": spec(scope, target, data, "base.pdf", no=int(target == cid)),
            },
        ),
    ]:
        row = {
            "cycle": i,
            "name": name,
            "lag": lag,
            "attempts": [],
            "trace": [],
            "status": "unknown",
        }
        single = name in ("new", "reuse")
        if single:
            row["clock_before"] = calibrate()
            row["key"] = args["headers"]["Idempotency-Key"]
        row["start"] = time.time()
        start = time.perf_counter()

        def send(url, method, row=row, **kw):
            res = backoff(s, url, method, row["attempts"], trace=row["trace"], **kw)
            row["status"] = res.status_code
            res.raise_for_status()
            return res.json()

        try:
            body = send(path, "POST" if args else "GET", **args)
            if name in ("search", "compare"):
                assert body["rows"][0]["version_id"] == rec["version_id"]
            if single:
                row["session"] = body["id"]
                up = "uploads/" + body["id"]
                staged = send(up + "/content", "PUT", data=data)
                auth = send(
                    up + "/delegation",
                    "POST",
                    json={"confirm": True, "sha256": staged["sha256"]},
                )
                queued = send(
                    up + "/dispatch",
                    "POST",
                    json={"delegation_id": auth["delegation_id"]},
                )
                row["dispatch_response"] = time.perf_counter() - start
                assert queued["upload_id"] == body["id"] and row["status"] == 202
                delay = 0.035
                while True:
                    state = send(up, "GET")
                    if state["registration"] == "accepted":
                        receipt = state["receipt"]
                        assert (
                            receipt["reused"] == (name == "reuse")
                            and receipt["contract_id"] == target
                        )
                        if name == "reuse":
                            assert (
                                receipt["version_id"] == rec["version_id"]
                                and receipt["task_id"] == rec["task_id"]
                            )
                        row["receipt"] = receipt
                        break
                    assert state["registration"] in (
                        "queued",
                        "submitting",
                        "retry",
                        "unknown",
                    )
                    if time.perf_counter() - start > 40:
                        raise TimeoutError()
                    time.sleep(delay)
                    delay = min(0.8, delay * 1.5)
            row["ok"] = True
        except (requests.Timeout, TimeoutError):
            row["status"] = "timeout"
        except (requests.RequestException, AssertionError, ValueError, KeyError) as err:
            row["error"] = type(err).__name__
        row["elapsed"] = time.perf_counter() - start
        if single:
            row["clock_after"] = calibrate()
        yield row


def batch_run(lib, folder, index, data, launch=None):
    s = token("writer")
    prefix = uuid4().hex
    rows = [make(i, prefix, data[(i - 1) % len(data)]) for i in range(1, 101)]
    if launch is not None:
        launch.set()
    start = time.time()
    payload = manifest(lib, rows)
    assert sum(x["size"] for x in rows) <= 512 << 20
    path, batch = confirm(s, payload, key())
    samples = []
    write(
        folder,
        f"manifest-{index}",
        {"payload": payload, "id": batch["id"], "start": start},
    )
    for i, item in enumerate(batch["items"]):
        statuses = []
        r = backoff(
            s,
            "uploads/" + item["upload_id"] + "/content",
            "PUT",
            statuses,
            trace=samples,
            data=data[i % len(data)],
        )
        if r.status_code != 200:
            write(folder, f"batch-failure-{index}", samples)
            raise AssertionError((i, r.status_code))
    bp, body = bulk(s, batch)
    decisions = enqueue(s, bp, body)
    assert bp == path and len(decisions["items"]) == 100
    stop = time.time()
    write(
        folder,
        f"queued-{index}",
        {"start": start, "stop": stop, "attempts": samples, "decisions": decisions},
    )
    print(
        index,
        batch["id"],
        "queued seconds",
        round(stop - start, 3),
        "busy",
        sum(x["status"] == 429 for x in samples),
        flush=True,
    )
    return batch["id"]


def list_ids(ids):
    return ",".join("'" + str(UUID(v)) + "'" for v in ids)


def backlog(ids):
    if not ids:
        return {}
    return query(f"""SELECT count(*) AS total,count(*) FILTER(WHERE d.state='queued') AS queued,
       count(*) FILTER(WHERE d.state='accepted') AS accepted,count(*) FILTER(WHERE d.state IN ('dead','stopped')) AS failures,
       count(*) FILTER(WHERE v.state='ready') AS ready,extract(epoch FROM clock_timestamp()) AS measured
       FROM uploads.dispatches d JOIN uploads.sessions u ON d.session_id=u.id
       LEFT JOIN contract_versions v ON v.id=(u.receipt->>'version_id')::uuid
       WHERE d.batch IN ({list_ids(ids)})""")[0]


def ledger(ids, folder):
    rows = query(f"""SELECT i.batch,i.row_key,d.session_id,d.event_id,d.generation,d.execution,d.attempts,
        d.state,d.queued_at,d.claimed_at,pg_xact_commit_timestamp(d.xmin) AS registered,
        pg_xact_commit_timestamp(t.xmin) AS ready,t.id AS task,v.id AS version,v.sha256,
        u.sha=v.sha256 AND v.size_bytes=u.bytes AND v.tenant_id=u.tenant AND t.version_id=v.id
        AND u.formal_version IS NOT NULL AND d.state='accepted' AND u.state='accepted'
        AND t.status='succeeded' AND v.state='ready' AND c.current_version_id=v.id AND c.latest_version_no=1
        AND NOT (u.receipt->>'reused')::boolean AND d.execution=1 AND d.generation=1
        AND EXISTS(SELECT 1 FROM contract_audit a WHERE a.version_id=v.id AND a.action='contract.version_uploaded') AS matched
       FROM uploads.dispatches d JOIN uploads.sessions u ON u.id=d.session_id
       JOIN uploads.items i ON i.session_id=u.id JOIN contract_versions v ON v.id=(u.receipt->>'version_id')::uuid
       JOIN contracts c ON c.id=v.contract_id JOIN contract_tasks t ON t.id=(u.receipt->>'task_id')::uuid
       WHERE d.batch IN ({list_ids(ids)}) ORDER BY i.batch,i.row_key""")
    write(folder, "batch-ledger", rows)
    assert len(rows) == len(ids) * 100 and all(
        x["matched"] and x["registered"] and x["ready"] for x in rows
    )
    for k in ("session_id", "event_id", "version", "task"):
        assert len({x[k] for x in rows}) == len(rows)


def drain(ids, folder):
    start = time.monotonic()
    last = 0
    with (folder / "drain.jsonl").open("a", encoding="utf8") as log:
        while True:
            stats = backlog(ids)
            print(json.dumps(stats), file=log, flush=True)
            if stats["ready"] >= last + 50 or stats["failures"]:
                last = stats["ready"]
                print(stats, flush=True)
            if stats["ready"] == len(ids) * 100:
                break
            if stats["failures"] or time.monotonic() - start > 3600:
                raise RuntimeError(stats)
            time.sleep(3)
    return stats


def calibrate_row(row):
    """Partition PG times across a VM clock step using causal HTTP bounds.

    Raw endpoints, PG timestamps and the original midpoint remain auditable.
    Discard no requests. If a correction is ambiguous, use the upper estimate
    for the jump and show sensitivity over the entire monotonic interval.
    """
    a, b = row["clock_before"], row["clock_after"]
    pts = [row["db"][k] - row["start"] for k in ("queued", "claimed", "registered")]
    midpoint = (a["offset"] + b["offset"]) / 2
    jump = abs(a["offset"] - b["offset"])
    estimate = pts[2] - midpoint
    error = (a["rtt"] + b["rtt"]) / 4 + jump / 2
    lower = 0
    for step in row["trace"]:
        if step["phase"] == "dispatch" and step["status"] == 202:
            break
        lower += step["elapsed"] + step["wait"]
    upper = row["elapsed"]
    wait = pts[1] - pts[0]
    execution = pts[2] - pts[1]
    method = "midpoint"
    if row.get("ok") and (
        jump > 0.02 or not lower <= estimate <= upper or wait < 0 or execution < 0
    ):
        feasible = []
        slack = max(a["rtt"], b["rtt"]) / 2 + 0.002
        for n in range(4):
            q, c, r = [x - (a if i < n else b)["offset"] for i, x in enumerate(pts)]
            if (
                lower - slack <= q <= row["dispatch_response"] + slack
                and q <= c <= r <= upper + slack
            ):
                feasible.append((r, c - q, r - c))
        if feasible:
            estimate, wait, execution = max(feasible)
            method = "clock_step"
        else:
            # The whole interval is reported. No precise decomposition can
            # be inferred when neither observed endpoint order is possible.
            estimate, wait, execution = upper, None, None
            method = "observed_bound"
        lo, hi = lower, upper
    else:
        lo, hi = max(0, estimate - error), estimate + error
    row.update(
        uncorrected=pts[2] - midpoint,
        registration=estimate,
        registration_lower=lo,
        registration_upper=hi,
        clock_error=error,
        calibration=method,
        queue_wait=wait,
        execution=execution,
    )


def summarize(folder):
    rows = [
        json.loads(line)
        for line in (folder / "samples.jsonl").read_text("utf8").splitlines()
    ]
    singles = [r for r in rows if r["name"] in ("new", "reuse") and r.get("session")]
    records = (
        query(f"""SELECT u.id,u.request_key,d.event_id,d.execution,d.generation,
      extract(epoch FROM d.queued_at) AS queued,extract(epoch FROM d.claimed_at) AS claimed,
      extract(epoch FROM pg_xact_commit_timestamp(d.xmin)) AS registered,
      extract(epoch FROM pg_xact_commit_timestamp(t.xmin)) AS ready,t.status,v.state,
      t.id AS task,v.id AS version,d.finished_at
      FROM uploads.sessions u JOIN uploads.dispatches d ON d.session_id=u.id
      JOIN contract_tasks t ON t.id=(u.receipt->>'task_id')::uuid
      JOIN contract_versions v ON v.id=t.version_id
      WHERE u.id IN ({list_ids([r["session"] for r in singles])}) AND d.state='accepted'""")
        if singles
        else []
    )
    by_id = {r["id"]: r for r in records}
    for row in singles:
        proof = by_id.get(row["session"])
        if not proof:
            row["ok"] = False
            continue
        row["db"] = proof
        assert proof["request_key"] == row["key"]
        calibrate_row(row)
        row["dispatch"] = sum(
            i["elapsed"] + i["wait"] for i in row["trace"] if i["phase"] == "dispatch"
        )
        if row["name"] == "new" and proof["state"] == "ready":
            row["ready_wait"] = proof["ready"] - proof["registered"]
        if row.get("ok"):
            assert (
                proof["version"] == row["receipt"]["version_id"]
                and proof["task"] == row["receipt"]["task_id"]
            )
    write(folder, "timings", rows)
    report = {}
    for name in ("list", "search", "compare", "new", "reuse", "single"):
        items = [
            r
            for r in rows
            if r["name"] == name or name == "single" and r["name"] in ("new", "reuse")
        ]
        wall = rows[-1]["start"] + rows[-1]["elapsed"] - rows[0]["start"]
        stats = {
            "total": len(items),
            "failures": sum(not x.get("ok") for x in items),
            "timeouts": sum(x["status"] == "timeout" for x in items),
            "busy": sum(x["attempts"].count(429) for x in items),
            "ops_per_min": round(sum(bool(x.get("ok")) for x in items) * 60 / wall, 3),
        }
        for metric in (
            "elapsed",
            "registration",
            "queue_wait",
            "dispatch",
            "dispatch_response",
            "clock_error",
            "ready_wait",
        ):
            observations = [x[metric] for x in items if metric in x]
            if observations:
                stats[metric] = percentiles(observations)
        report[name] = stats
    write(folder, "latency", report)
    print(folder.name, json.dumps(report["single"]), flush=True)
    return report


def seed(s, data):
    lib = fresh_library()
    cid = create(s, lib)
    rec = submit(s, stage(s, spec(lib, cid, data, "base.pdf"), data))
    assert wait(s, cid, rec["version_id"])["state"] == "ready"
    return lib, cid, rec


def prepare_backlog(lib, folder, data):
    """Accumulate ten batches and restore both gates on success or failure."""
    gate(batch_consume=False, batch_publish=False)
    try:
        ids = [batch_run(lib, folder, n, data) for n in range(10)]
        initial = backlog(ids)
        assert initial["total"] == initial["queued"] == 1000 and not initial["accepted"]
        write(folder, "initial", initial)
        print("before resume", initial, flush=True)
        return ids
    finally:
        gate(batch_publish=True, batch_consume=True)


def run(source, mode, rounds, cycles):
    assert mode in ("ordinary", "mixed", "backlog")
    assert sql("SHOW track_commit_timestamp") == "on"
    assert (
        sql("SELECT count(*) FROM contract_tasks WHERE status IN ('queued','running')")
        == "0"
    )
    flow = query("""SELECT single_admit,single_publish,single_consume,batch_admit,batch_publish,batch_consume,
          document_owner,batch_per_manifest,batch_inflight,document_backlog_limit,import_writer,document_writer
          FROM uploads.flow CROSS JOIN uploads.event_sources""")[0]
    assert flow["document_owner"] == "go"
    assert flow["import_writer"] == flow["document_writer"] in ("legacy", "shared")
    assert all(flow[k] for k in flow if k.endswith(("_admit", "_publish", "_consume")))
    assert (
        sql("""SELECT NOT EXISTS (SELECT FROM uploads.event_backlog WHERE state<>'isolated')
          AND NOT EXISTS (SELECT FROM uploads.dispatches WHERE state NOT IN ('accepted','stopped','dead'))""")
        == "t"
    )
    folder = LAB / ("async-" + mode + "-" + str(time.time_ns()))
    folder.mkdir()
    print(folder.name, flush=True)
    single = (source / "baseline-51.pdf").read_bytes()
    data = [(source / f"case-{i}.pdf").read_bytes() for i in range(1, 71)]
    s = token("writer")
    scope, cid, rec = seed(s, single)
    targets = [create(s, scope) if i % 2 == 0 else cid for i in range(rounds * cycles)]
    lib = fresh_library()
    write(
        folder,
        "config",
        {
            "scope": scope,
            "library": lib,
            "cid": cid,
            "mode": mode,
            "flow": flow,
            "rounds": rounds,
            "cycles": cycles,
            "interval": 5,
            "size": len(single),
            "sha256": sha256(single).hexdigest(),
            "batch_hashes": [sha256(x).hexdigest() for x in data],
        },
    )
    ids = []
    with (
        Monitor(folder, "system"),
        clock() as calibrate,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        warm = []
        for i in range(2):
            warm.extend(
                interactive(s, scope, cid, rec, single, cid, -1 - i, 0, calibrate)
            )
            time.sleep(5)
        write(folder, "warmup", warm)
        if mode == "backlog":
            ids = prepare_backlog(lib, folder, data)
        windows = []
        with (folder / "samples.jsonl").open("x", encoding="utf8") as f:
            for trial in range(rounds):
                future = None
                if mode == "mixed":
                    go = Event()
                    future = pool.submit(batch_run, lib, folder, trial, data, go)
                    assert go.wait(60)
                start = time.perf_counter()
                window = {"round": trial, "start": time.time()}
                for index in range(cycles):
                    due = start + index * 5
                    time.sleep(max(0, due - time.perf_counter()))
                    i = trial * cycles + index
                    for row in interactive(
                        s,
                        scope,
                        cid,
                        rec,
                        single,
                        targets[i],
                        i,
                        time.perf_counter() - due,
                        calibrate,
                    ):
                        print(json.dumps(row), file=f, flush=True)
                if future:
                    ids.append(future.result())
                time.sleep(max(0, start + cycles * 5 - time.perf_counter()))
                window.update(end=time.time(), backlog=backlog(ids))
                print("window", window, flush=True)
                windows.append(window)
                write(folder, "windows", windows)
                if mode == "mixed":
                    drain(ids, folder)
        if ids:
            final = drain(ids, folder)
            write(folder, "final", final)
            ledger(ids, folder)
    summarize(folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["ordinary", "mixed", "backlog", "summarize"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--cycles", type=int, default=20)
    args = parser.parse_args()
    if args.mode == "summarize":
        source = args.path.resolve()
        assert source.parent == LAB.resolve() and source.name.startswith("async-")
        # Keep measurements immutable when verifying a completed sample
        # window while the independent batch continues draining.
        copy = LAB / f"async-snapshot-{time.time_ns()}"
        copy.mkdir()
        for name in ("config.json", "windows.json", "samples.jsonl"):
            shutil.copyfile(source / name, copy / name)
        write(copy, "origin", {"folder": source.name, "time": time.time()})
        summarize(copy)
    else:
        run(args.path, args.mode, args.rounds, args.cycles)
