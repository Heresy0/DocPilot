"""Run under the isolated lab only. Reuse input bytes, never result sets."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event
from uuid import UUID

from batch import manifest, read, send, write
from lab import LAB, fresh_library, query, run
from mixed import interact, seed
from probe import create, key, spec, token, wait
from serial import reload_api, stages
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


def pipeline():
    rows = run(
        ["logs", "--no-color", "--no-log-prefix", "document-worker"], capture=True
    )
    return [
        json.loads(row.removeprefix("LAB_TIME "))
        for row in rows.splitlines()
        if row.startswith("LAB_TIME ")
    ]


def fixture():
    read_counts = "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8080/counts',timeout=3).read().decode())"
    return json.loads(
        run(
            ["exec", "-T", "contract-model-fixture", "python", "-c", read_counts],
            capture=True,
        )
    )


def trial(source, streams, commits, mixed, interval_ms=0, keep_service=False):
    if not keep_service:
        reload_api(False, streams, commits)
    settings = run(
        [
            "exec",
            "-T",
            "uploads",
            "printenv",
            "UPLOAD_STREAMS",
            "UPLOAD_COMMITS",
            "UPLOAD_NATIVE_SHA256",
        ],
        capture=True,
    ).splitlines()
    if settings != [str(streams), str(commits), "off"]:
        raise RuntimeError(
            "running streams, commits or checksum path do not match the requested trial"
        )
    folder = (
        LAB / f"{'mixed' if mixed else 'trial'}-{streams}-{commits}-{time.time_ns()}"
    )
    folder.mkdir()
    print(folder.name, flush=True)
    write(
        folder,
        "service",
        {
            "keep_service": keep_service,
            "streams": streams,
            "commits": commits,
            "native": False,
            "elapsed_clock": time.get_clock_info("perf_counter").implementation,
            "clock_resolution": time.get_clock_info("perf_counter").resolution,
        },
    )
    s = token("writer")
    baseline(s, source, folder)
    if mixed:
        daily = token("writer")
        sample = seed(daily, (source / "baseline-51.pdf").read_bytes())
        interact(daily, folder, "warmup", sample, count=2)
        interact(daily, folder, "ordinary", sample)
    offset = len(stages())
    timer_offset = len(pipeline())
    before = fixture()
    if mixed:
        start = Event()
        with ThreadPoolExecutor(1) as pool:
            measured = pool.submit(interact, daily, folder, "mixed", sample, start)
            send(s, folder, streams, commits, start, interval_ms)
            measured.result()
    else:
        send(s, folder, streams, commits)
    durations(folder)
    write(folder, "archive", stages()[offset:])
    measurements = pipeline()[timer_offset:]
    write(folder, "model", measurements)
    delta = {key: n - before[key] for key, n in fixture().items()}
    write(folder, "fixture", delta)
    assert delta["summary"] == 0
    assert (
        sum(r["stage"] == "embedding" and r["success"] for r in measurements) == 90
    ), len(measurements)
    assert sum(r["stage"] == "milvus" and r["success"] for r in measurements) == 90
    peak = run(
        ["exec", "-T", "uploads", "cat", "/sys/fs/cgroup/memory.peak"], capture=True
    )
    write(folder, "peak", int(peak))
    print("finished", folder.name, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("pairs", nargs="*", metavar="STREAMS/COMMITS")
    parser.add_argument("--mixed", action="store_true")
    parser.add_argument(
        "--keep-service",
        action="store_true",
        help="require the specified running configuration, never replace the container",
    )
    parser.add_argument(
        "--interval-ms",
        type=int,
        default=0,
        help="minimum launch interval for one 1/1 mixed run",
    )
    args = parser.parse_args()
    if not 0 <= args.interval_ms <= 3000 or (
        args.interval_ms and (args.pairs != ["1/1"] or not args.mixed)
    ):
        parser.error("interval requires --mixed 1/1 and a value from 0 to 3000 ms")
    if set(args.pairs) - {"1/1", "2/1", "2/2"}:
        parser.error("choose 1/1, 2/1 or 2/2")
    if args.keep_service and len(args.pairs) != 1:
        parser.error("provide the current STREAMS/COMMITS pair for --keep-service")
    source = (LAB / args.source).resolve()
    assert source.parent == LAB.resolve() and source.name.startswith("hundred-")
    try:
        for pair in args.pairs or ["1/1", "2/1", "2/2"]:
            trial(
                source,
                *map(int, pair.split("/")),
                args.mixed,
                args.interval_ms,
                args.keep_service,
            )
    finally:
        if not args.keep_service:
            reload_api()


if __name__ == "__main__":
    main()
