"""Read-only reduction of completed trial folders. No contract IDs or text in output."""

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from math import ceil
from statistics import median

from lab import LAB, PROJECT


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_text(encoding="utf8"))


def distributions(values):
    ordered = sorted(values)
    return (
        {
            "n": len(ordered),
            **{
                f"p{p}": round(ordered[ceil(p / 100 * len(ordered)) - 1], 5)
                for p in (50, 95, 99)
            },
        }
        if ordered
        else {}
    )


def storage(records):
    rows = defaultdict(list)
    for r in records:
        if "elapsed_us" in r:
            rows[r.get("stage", "registration")].append(r)
    return {
        k: {
            "bytes": sum(int(r.get("bytes", 0)) for r in v),
            "seconds": round(sum(int(r["elapsed_us"]) for r in v) / 1e6, 5),
            "failed": sum(
                r.get("success", "true") != "true" or r.get("code", "0") != "0"
                for r in v
            ),
            **distributions(int(r["elapsed_us"]) / 1e6 for r in v),
        }
        for k, v in rows.items()
    }


def serial(folder):
    out = {}
    for group in ("legacy", "full", "native"):
        trials = read(folder, group)
        out[group] = {
            label: {
                k: round(median(t[k] for t in rows), 5)
                for k in ("bytes", "stage", "accept", "ready")
            }
            for label, rows in [("text", trials[1:4]), ("large", trials[4:])]
        }
        if group != "legacy":
            out[group]["io"] = storage(read(folder, "io-" + group))
    return out


def attempt_summary(calls, duration):
    """Each trace belongs to one original operation. Count 429 separately."""
    if not all("attempt_trace" in r for r in calls):
        return {}
    phases = defaultdict(list)
    for row in calls:
        groups = defaultdict(list)
        for attempt in row["attempt_trace"]:
            groups[attempt["phase"]].append(attempt)
        for phase, group in groups.items():
            assert [a["attempt"] for a in group] == list(range(1, len(group) + 1))
            assert all(a["status"] == 429 for a in group[:-1])
            phases[phase].append(group)
    result = {}
    for phase, groups in phases.items():
        attempts = [a for g in groups for a in g]
        done = [g for g in groups if g[-1]["status"] in (200, 201, 202)]
        failed = len(groups) - len(done)
        result[phase] = {
            "operations": len(groups),
            "attempts": len(attempts),
            "429": sum(a["status"] == 429 for a in attempts),
            "timeouts": sum(a["status"] == "timeout" for a in attempts),
            "wait_seconds": round(sum(a["wait"] for a in attempts), 5),
            "failed": failed,
            "failure_pct": round(100 * failed / len(groups), 3),
            "final_status": Counter(str(g[-1]["status"]) for g in groups),
            "success_per_min": round(60 * len(done) / duration, 3),
            "attempt_seconds": distributions(a["elapsed"] for a in attempts),
            "success_seconds": distributions(
                sum(a["elapsed"] + a["wait"] for a in g) for g in done
            ),
        }
    return {"phases": result}


def interactive(*folders):
    table = {}
    for mode in ("ordinary", "mixed"):
        windows = [read(folder, mode) for folder in folders]
        rows = [r for window in windows for r in window]
        # Pool the operations themselves. Exclude gaps between independent runs.
        duration = sum(
            max(r["start"] + r["elapsed"] for r in window)
            - min(r["start"] for r in window)
            for window in windows
        )
        for api in sorted({r["name"] for r in rows}):
            calls = [r for r in rows if r["name"] == api]
            success = [r["elapsed"] for r in calls if r["status"] in (200, 201, 202)]
            table.setdefault(api, {})[mode] = {
                **distributions(success),
                "observed_seconds": round(duration, 4),
                "success_per_min": round(60 * len(success) / duration, 3),
                "429": sum(r["attempts"].count(429) for r in calls),
                "failed": len(calls) - len(success),
                "failure_pct": round(100 * (len(calls) - len(success)) / len(calls), 3),
                **attempt_summary(calls, duration),
                "maximum_launch_lag": round(max(r["lag"] for r in calls), 4),
                "timeouts": sum(r["status"] == "timeout" for r in calls),
            }
    for v in table.values():
        if "p95" in v["mixed"] and "p95" in v["ordinary"]:
            v["p95_change_pct"] = round(
                (v["mixed"]["p95"] / v["ordinary"]["p95"] - 1) * 100, 1
            )
    return table


def system(folder):
    sk = []
    db = []
    cpu = defaultdict(list)
    memory = defaultdict(list)
    polls = 0
    for f in sorted(folder.glob("*-system.jsonl")):
        for line in f.read_text().splitlines():
            row = json.loads(line)
            polls += 1
            if "error" in row:
                continue
            db.append(row["db"])
            for service in row["stats"]:
                name = service["Name"].removeprefix(PROJECT + "-").removesuffix("-1")
                cpu[name].append(float(service["CPUPerc"].rstrip("%")))
                used = service.get("MemUsage", "").split("/")[0].strip()
                size = re.fullmatch(r"(\d+(?:\.\d+)?)(B|KiB|MiB|GiB)", used)
                if size:
                    scale = {"B": 2**-20, "KiB": 2**-10, "MiB": 1, "GiB": 1024}
                    memory[name].append(float(size[1]) * scale[size[2]])
                if name == "uploads":
                    sk.append((row["time"], service["NetIO"], service["BlockIO"]))
    result = {
        "samples": len(db),
        "missing_samples": polls - len(db),
        "cpu_peak_pct": {name: max(values) for name, values in cpu.items()},
    }
    if memory:
        result["sampled_memory_peak_mib"] = {
            name: round(max(values), 3) for name, values in memory.items()
        }
    if db:
        result["db_peak"] = {
            k: max(row[k] or 0 for row in db)
            for k in (
                "connections",
                "blocked",
                "lock_age",
                "backlog",
                "outbox_age",
                "queued",
                "unsettled",
                "deadlocks",
            )
        }
    if sk:
        result.update(upload_net_io=max(sk)[1], upload_disk_io=max(sk)[2])
    if (folder / "peak.json").exists():
        result["go_cgroup_peak"] = read(folder, "peak")
    return result


def batch(folder):
    setup = read(folder, "batch")
    start = setup["start"]
    expected = read(folder, "expected")
    timings = read(folder, "responses")
    after = read(folder, "after-timeline")[-1][0]
    before = read(folder, "before-timeline")[-1][0]
    end = max(t["accepted"] for t in timings)
    assert len(expected) == len(timings) == 100
    assert len(read(folder, "verified")) == 95
    initial = read(folder, "count-initial")
    counts = read(folder, "count-after")
    assert counts == read(folder, "count-replayed")
    # The target numbers and UUIDs change per run. Compare ordered original bytes.
    ordered = sha256()
    for row in expected:
        data = (folder / row["filename"]).read_bytes()
        assert len(data) == row["size"] and sha256(data).hexdigest() == row["sha256"]
        ordered.update(bytes.fromhex(row["sha256"]))
    accepted = [t for t in timings if t["response"].get("receipt")]
    new = {t["key"]: t for t in accepted if not t["response"]["receipt"]["reused"]}
    assert len(accepted) == 95 and len(new) == 90
    info = {
        "streams": setup["streams"],
        "commits": setup["commits"],
        "interval_ms": setup.get("interval_ms", 0),
        "ordered_input_hash": ordered.hexdigest(),
        "deltas_after_review": {k: v - initial[k] for k, v in counts.items()},
        "replay_unchanged": True,
        "bytes": sum(r["size"] for r in expected),
        "files": Counter(r["category"] for r in expected),
        "before": read(folder, "before")["counts"],
        "after": read(folder, "after")["counts"],
        "status": Counter(t["attempts"][-1] for t in timings),
        "429": sum((t["attempts"] + t.get("puts", [])).count(429) for t in timings),
        "submit_window": round(end - start, 4),
        "mib_s": round(sum(r["size"] for r in expected) / 2**20 / (end - start), 4),
        "batch_to_accept": distributions(t["accepted"] - start for t in accepted),
        "review_start": round(before - start, 4),
        "auto_drain_after_submit": round(before - end, 4),
        "last_ready": round(after - start, 4),
        "review_and_finish": round(after - before, 4),
        "new_ready_per_min": round(90 * 60 / (after - start), 3),
        "accepted": distributions(t["accepted"] - t["start"] for t in accepted),
        "staged": distributions(t["staged"] - t["start"] for t in timings),
        "created": distributions(
            t["accepted"] - t["start"]
            for t in new.values()
            if t["response"]["receipt"]["number"] == 1
        ),
        "appended": distributions(
            t["accepted"] - t["start"]
            for t in new.values()
            if t["response"]["receipt"]["number"] == 2
        ),
        "system": system(folder),
        **attempt_summary(timings, end - start),
    }
    if (folder / "service.json").exists():
        info["service"] = read(folder, "service")
    if (folder / "durations.json").exists():
        rows = read(folder, "durations")
        for name in (
            "ready_seconds",
            "queue_seconds",
            "parse_seconds",
            "index_seconds",
            "review_seconds",
        ):
            info[name] = distributions(r[name] for r in rows if r[name] is not None)
        info["total_seconds"] = distributions(
            r["ready_seconds"]
            + new[r["row_key"]]["accepted"]
            - new[r["row_key"]]["start"]
            for r in rows
        )
        info["batch_to_ready"] = distributions(
            r["ready_seconds"] + new[r["row_key"]]["accepted"] - start for r in rows
        )
        info["io"] = storage(read(folder, "archive"))
    if (folder / "model.json").exists():
        model = read(folder, "model")
        info["fixture"] = read(folder, "fixture")
        info["pipeline"] = {}
        for stage in ("embedding", "milvus"):
            calls = [r for r in model if r["stage"] == stage]
            info["pipeline"][stage] = {
                **distributions(r["seconds"] for r in calls),
                "total": round(sum(r["seconds"] for r in calls), 5),
                "bytes": sum(r.get("bytes", 0) for r in calls),
                "items": sum(r["items"] for r in calls),
                "failed": sum(not r["success"] for r in calls),
            }
    if (folder / "mixed.json").exists():
        info["interactive"] = interactive(folder)
    return info


def pool_mixed(names):
    folders = [(LAB / name).resolve() for name in names]
    if not folders or len(set(folders)) != len(folders):
        raise ValueError("supply each mixed trial exactly once")
    reference = None
    for path in folders:
        assert path.parent == LAB.resolve() and path.name.startswith("mixed-")
        report = batch(path)
        service = report["service"]
        assert "elapsed_clock" in service
        for mode in ("ordinary", "mixed"):
            calls = read(path, mode)
            assert Counter(c["name"] for c in calls) == {
                "list": 20,
                "search": 20,
                "compare": 20,
                "single": 20,
            }
            assert all("attempt_trace" in c for c in calls)
        setup = service, report["interval_ms"], report["ordered_input_hash"]
        if reference is not None and reference != setup:
            raise ValueError(
                "mixed trials must use identical inputs, settings and clocks"
            )
        reference = setup
    return interactive(*folders)


def verified_rows(folder):
    """Reduce the full audit to one safe line per original revision."""
    expected = read(folder, "expected")
    before, after, fixed = (
        read(folder, name)["items"] for name in ("before", "after", "correction")
    )
    evidence = read(folder, "event-check")["items"]
    files = read(folder, "verified")
    sources = read(folder, "sources")
    assert len(files) == len(sources) == 95 and len(expected) == 100
    downloads = {v["upload"]: (v, h) for v, h in zip(files, sources, strict=True)}
    sql = read(folder, "sql")
    rows = []
    for i, (plan, old, row, new, check) in enumerate(
        zip(expected, before, after, fixed, evidence, strict=True), 1
    ):
        key = f"R{i:03}"
        assert (
            key
            == plan["row_key"]
            == old["row_key"]
            == row["row_key"]
            == check["key"]
            == new["row_key"]
        )
        assert (
            row["upload_id"] == old["upload_id"] == check["id"] and check["stable_key"]
        )
        assert check["batch_revision"] == row["revision"] == 1
        assert check["bytes"] == plan["size"] and check["sha"] == plan["sha256"]
        assert (
            old["state"] == plan["expected"] and row["registration"] == check["state"]
        )
        if i == 96:
            assert (
                new["revision"] == 2
                and new["state"] == "ready"
                and new["upload_id"] != row["upload_id"]
            )
        else:
            assert new == row
        assert plan["mode"] in {"create", "append"} and plan["category"] in {
            "pdf",
            "docx",
            "scan",
            "reuse",
            "reject",
        }
        assert plan["location"] in {"page", "paragraph", None}
        events = check["events"] or []
        action, location, number = "rejected", "", ""
        if plan["category"] == "reject":
            assert row["issue"] == "invalid_content" and "receipt" not in row
            assert not events and not check["candidate"] and row["state"] == "failed"
        else:
            rec = row["receipt"]
            verified, hit = downloads[row["upload_id"]]
            assert verified["receipt"] == rec and verified["sha256"] == check["sha"]
            assert [check[k] for k in ("contract", "version", "task")] == [
                rec[k] for k in ("contract_id", "version_id", "task_id")
            ]
            assert check["consistent"] and sql[check["id"]][:3] == [
                check["sha"],
                check["version"],
                hit["chunk_id"],
            ]
            assert (
                row["state"] == "ready"
                and rec["task"] == "succeeded"
                and rec["current"]
            )
            assert rec["reused"] == (plan["category"] == "reuse")
            action = "reuse" if rec["reused"] else "new"
            number = rec["number"]
            assert number == plan["initial"] + int(not rec["reused"])
            assert len(events) == 1 + int(plan["category"] == "scan")
            assert all(e["published"] and e["kind"] == "index" for e in events)
            assert sum(e["initial_here"] for e in events) == int(not rec["reused"])
            position = (
                hit["page"]
                if plan["location"] == "page"
                else hit["source_anchor"]["paragraph"]
            )
            assert hit["text"].strip() and position >= 1
            location = f"{plan['location']}-{int(position)}"
        rows.append(
            {
                "row": key,
                "mode": plan["mode"],
                "category": plan["category"],
                "bytes": check["bytes"],
                "revision": row["revision"],
                "transfer": row["transfer"],
                "registration": check["state"],
                "action": action,
                "initial_version": plan["initial"],
                "result_version": number,
                "new_events": sum(e["initial_here"] for e in events),
                "review_events": max(0, len(events) - 1),
                "before_review": old["state"],
                "after_review": row["state"],
                "download_sha256": "matched" if location else "",
                "source": location,
                "issue": row.get("issue", ""),
                "after_fix_revision": new["revision"],
                "after_fix_state": new["state"],
            }
        )
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--pool-mixed"]:
        print(json.dumps(pool_mixed(sys.argv[2:]), indent=2))
        sys.exit()
    if len(sys.argv) == 3 and sys.argv[1] == "--rows":
        folder = (LAB / sys.argv[2]).resolve()
        assert folder.parent == LAB.resolve() and folder.name.startswith(
            ("hundred-", "trial-")
        )
        verified_rows(folder)
        sys.exit()
    reports = {}
    for name in sys.argv[1:]:
        item = (LAB / name).resolve()
        assert item.parent == LAB.resolve() and item.is_dir()
        reports[name] = serial(item) if item.name.startswith("serial-") else batch(item)
    print(json.dumps(reports, indent=2))
