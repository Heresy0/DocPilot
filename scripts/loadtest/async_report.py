"""Summarize complete synthetic runs without modifying the raw observations."""

import argparse
import json
import re
import statistics as st
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from async_benchmark import calibrate_row, percentiles
from batch import read
from lab import LAB


def size(value):
    m = re.fullmatch(r"([0-9.]+)\s*([kKMGT]?i?)B", value.strip())
    assert m, value
    prefix = m[2].lower()
    power = "kmgt".index(prefix[0]) + 1 if prefix else 0
    return float(m[1]) * (1024 if prefix.endswith("i") else 1000) ** power


def io(row, name):
    return [sum(size(v) for v in s[name].split("/")) for s in row["stats"]]


def time_before_queue(r):
    """Client start to persisted dispatch's queued_at, including HTTP backoff."""
    if r["queue_wait"] is None or r["execution"] is None:
        return None
    return r["registration"] - r["queue_wait"] - r["execution"]


def system(folder, windows):
    rows = [
        json.loads(line)
        for line in (folder / "system-system.jsonl").read_text().splitlines()
    ]
    valid = [r for r in rows if not r.get("error")]
    result = {"samples": len(valid), "errors": len(rows) - len(valid)}
    for label, samples in [
        (
            "window",
            [
                r
                for r in valid
                if any(w["start"] <= r["time"] <= w["end"] for w in windows)
            ],
        ),
        ("including_drain", valid),
    ]:
        assert samples
        cpus = [
            sum(float(container["CPUPerc"][:-1]) for container in r["stats"])
            for r in samples
        ]
        db = [r["db"] for r in samples]
        elapsed = samples[-1]["time"] - samples[0]["time"]
        rollbacks = db[-1]["xact_rollback"] - db[0]["xact_rollback"]
        per_service = {}
        for row in samples:
            for service in row["stats"]:
                per_service.setdefault(service["Name"], []).append(
                    float(service["CPUPerc"][:-1])
                )
        observation = {
            "cpu_mean_by_service": {
                key: round(st.mean(values), 2) for key, values in per_service.items()
            },
            "db_rollbacks_per_s": round(rollbacks / elapsed, 3)
            if elapsed > 0 and rollbacks >= 0
            else None,
            "n": len(samples),
            "peak_mib": round(
                max(
                    sum(size(c["MemUsage"].split("/")[0]) for c in r["stats"])
                    for r in samples
                )
                / 2**20,
                2,
            ),
            "cpu_mean": round(st.mean(cpus), 2),
            "cpu_peak": max(cpus),
            "lock_peak": max(r["blocked"] for r in db),
            "lock_age_s": max(r["lock_age"] or 0 for r in db),
            "deadlocks": db[-1]["deadlocks"] - db[0]["deadlocks"],
            "connection_peak": max(r["connections"] for r in db),
            "document_waiting_peak": max(r["queued"] for r in db),
            "document_pending_peak": max(r["backlog"] for r in db),
        }
        # Docker stats are rounded cumulative counters. Include only services
        # with stable IDs and never infer rates across a counter reset.
        for metric in ("NetIO", "BlockIO"):
            first = {
                s["ID"]: v
                for s, v in zip(
                    samples[0]["stats"], io(samples[0], metric), strict=True
                )
            }
            last = {
                s["ID"]: v
                for s, v in zip(
                    samples[-1]["stats"], io(samples[-1], metric), strict=True
                )
            }
            assert first.keys() == last.keys()
            observation[metric + "_mib"] = round(
                sum(max(0, last[k] - first[k]) for k in first) / 2**20, 2
            )
        result[label] = observation
    return result


def stamp(date):
    return datetime.fromisoformat(date).timestamp()


def analyze(folder, mode):
    cfg = read(folder, "config")
    assert cfg["mode"] == mode
    windows = read(folder, "windows")
    assert len(windows) == cfg["rounds"]
    rows = read(folder, "timings")
    per_window = cfg["cycles"]
    counts = Counter(r["name"] for r in rows)
    for name in ["list", "search", "compare"]:
        assert counts[name] == len(windows) * per_window
    singles = [r for r in rows if r["name"] in ("reuse", "new")]
    assert len({r["key"] for r in singles}) == len(singles) == len(windows) * per_window
    complete = [r for r in singles if "db" in r]
    metrics = read(folder, "latency")
    for r in complete:
        calibrate_row(r)
    for name in ("new", "reuse", "single"):
        group = [r for r in complete if name == "single" or r["name"] == name]
        metrics[name]["before_queue"] = percentiles(
            [time_before_queue(r) for r in group]
        )
        for key in (
            "registration",
            "registration_lower",
            "registration_upper",
            "execution",
            "queue_wait",
        ):
            metrics[name][key] = percentiles([r[key] for r in group])
    first = windows[0]["start"]
    phases = {
        name: percentiles(
            [
                sum(t["elapsed"] + t["wait"] for t in r["trace"] if t["phase"] == name)
                for r in complete
            ]
        )
        for name in ["uploads", "content", "delegation", "dispatch"]
    }
    for name, key in (("new", "new_execution"), ("reuse", "reuse_execution")):
        phases[key] = percentiles(
            [r["execution"] for r in complete if r["name"] == name]
        )
    result = {
        "source": folder.name,
        "clock_corrected": True,
        "metrics_ms": metrics,
        "clock_adjustments": [
            {
                k: r[k]
                for k in (
                    "cycle",
                    "name",
                    "calibration",
                    "uncorrected",
                    "registration",
                    "registration_lower",
                    "registration_upper",
                )
            }
            for r in complete
            if r["calibration"] != "midpoint"
        ],
        "phases_ms": phases,
        "resources": system(folder, windows),
        "status": dict(Counter(str(r["status"]) for r in rows)),
        "failures": sum(not r.get("ok") for r in rows),
        "warmup_failures": sum(not r.get("ok") for r in read(folder, "warmup")),
        "rounds_ms": [
            percentiles(
                [
                    r["registration"]
                    for r in complete
                    if r["cycle"] // per_window == w["round"]
                ]
            )
            for w in windows
        ],
        "measurement_s": round(sum(w["end"] - w["start"] for w in windows), 3),
        "ready_samples": sum("ready_wait" in r for r in singles),
        "last_end": windows[-1]["end"],
        "batch_windows": [w["backlog"] for w in windows],
    }
    if mode == "ordinary":
        return result, cfg
    outcomes = read(folder, "batch-ledger")
    expected = 1000 if mode == "backlog" else len(windows) * 100
    assert len(outcomes) == expected and all(x["matched"] for x in outcomes)
    ordered = sorted(stamp(x["ready"]) for x in outcomes)
    plans = [read(folder, "queued-" + str(i)) for i in range(expected // 100)]
    delay = st.median(x["clock_before"]["offset"] for x in singles)
    origin = first + delay
    start = plans[0]["start"] + delay
    through = ordered[-1] - start
    drain = ordered[-1] - origin
    rows = [t for s in plans for t in s["attempts"]]
    result["batch"] = {
        "total": len(outcomes),
        "initial": read(folder, "initial") if mode == "backlog" else None,
        "start_to_ready_s": round(through, 3),
        "from_window_start_s": round(drain, 3),
        "ready_per_min": round(expected * 60 / through, 3),
        "ready_per_min_after_start": round(expected * 60 / drain, 3),
        "ready_before_first_single": sum(
            t < min(x["db"]["registered"] for x in complete) for t in ordered
        ),
        "single_before_last_batch": sum(
            r["db"]["registered"] < ordered[-1] for r in complete
        ),
        "busy": sum(t["status"] == 429 for t in rows),
        "queued_s": [round(s["stop"] - s["start"], 3) for s in plans],
        "registration_to_ready_ms": percentiles(
            [stamp(x["ready"]) - stamp(x["registered"]) for x in outcomes]
        ),
    }
    return result, cfg


def compare(folders):
    reports = {}
    common = None
    for mode, folder in zip(("ordinary", "mixed", "backlog"), folders, strict=True):
        report, cfg = analyze(folder, mode)
        fingerprint = {
            k: cfg[k]
            for k in ("sha256", "batch_hashes", "rounds", "cycles", "size", "interval")
        }
        if "flow" in cfg:
            fingerprint["flow"] = cfg["flow"]
        assert common == fingerprint or common is None
        common = fingerprint
        reports[mode] = report
    comparisons = {}
    for name in ("new", "reuse", "single"):
        baseline = reports["ordinary"]["metrics_ms"][name]["registration"]["p95"]
        comparisons[name] = {}
        for mode in ("mixed", "backlog"):
            val = reports[mode]["metrics_ms"][name]["registration"]["p95"]
            comparisons[name][mode] = {
                "ratio": round(val / baseline, 4),
                "delta_pct": round((val / baseline - 1) * 100, 3),
            }
    backlog = reports["backlog"]
    measured = all(
        r["failures"] == 0 and r["ready_samples"] == r["metrics_ms"]["new"]["total"]
        for r in reports.values()
    )
    eligible = (
        measured
        and common["rounds"] >= 3
        and common["cycles"] >= 20
        and common["interval"] == 5
        and backlog["batch"]["initial"]["queued"] == 1000
        and backlog["batch"]["initial"]["accepted"] == 0
    )
    result = {
        "runs": reports,
        "eligible": eligible,
        "common": common,
        "comparisons": comparisons,
        "target_with_clock_sensitivity": bool(
            eligible
            and backlog["metrics_ms"]["single"]["registration_upper"]["p95"]
            <= 1.2
            * reports["ordinary"]["metrics_ms"]["single"]["registration_lower"]["p95"]
        ),
        "target_met": bool(
            eligible
            and backlog["metrics_ms"]["single"]["registration"]["p95"]
            <= 1.2 * reports["ordinary"]["metrics_ms"]["single"]["registration"]["p95"]
        ),
    }
    dest = LAB / f"async-comparison-{time.time_ns()}.json"
    dest.write_text(json.dumps(result, indent=2), "utf8")
    print(dest.name, comparisons, "complete", measured, "target", result["target_met"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folders", type=Path, nargs=3)
    compare(p.parse_args().folders)
