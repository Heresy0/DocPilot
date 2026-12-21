"""Bounded one-shot cleaner. Invoked under the same host lock as maintenance."""
import json
import time

from backup import atomic, sql
from stack import require

TOTALS = """SELECT count(*), coalesce(sum(reserved_bytes),0) FROM uploads.cleanup_candidates"""
FIELDS = ("scanned", "skipped", "sessions", "objects", "bytes")


def run_cleanup(s, *, apply=False, scheduled=False):
    from async_stack import position
    require(not any((s.state / name).exists() for name in ("transaction.json", "gate/maintenance")),
            "Maintenance is in progress")
    require(position(s) == "async|go|shared|shared", "Unexpected event ownership")
    marker = s.state / "cleanup-enabled"
    if scheduled:
        require(apply and marker.read_text().strip() == s.release["config"], "Review first cleanup")
    start = time.monotonic()
    path = s.state / "cleanup.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    totals = dict.fromkeys(FIELDS, 0)
    preview = s.state / "cleanup-preview.json"
    scope = ""
    if apply and not scheduled:
        reviewed = json.loads(preview.read_text())
        require(reviewed["config"] == s.release["config"] and 0 <= time.time()-reviewed["time"] < 1800
                and len(reviewed["scope"]) == 64, "Refresh cleanup preview")
        scope = reviewed["scope"]
    success = False
    try:
        count, size = map(int, sql(s, TOTALS).split("|"))
        print(f"Eligible sessions={count} reserved_bytes={size}", flush=True)
        for _ in range(8 if scheduled else 1):
            args = ["run", "--rm", "--no-deps", "-T", "upload-cleaner", "clean"]
            if scope:
                args[1:1] = ["-e", "CLEANUP_EXPECTED_SCOPE=" + scope]
            if apply:
                args.append("--apply")
            batch = json.loads(s.compose(*args, timeout=280))
            require(all(type(batch[k]) is int and batch[k] >= 0 for k in FIELDS)
                    and batch["scanned"] == batch["sessions"] + batch["skipped"] <= 500,
                    "Invalid cleanup result")
            for key in totals:
                totals[key] += batch[key]
            if batch["scanned"] < 500 or not batch["sessions"] or time.monotonic() - start > 240:
                break
        if not apply:
            atomic(preview, json.dumps(dict(config=s.release["config"], time=time.time(), scope=batch["scope"])))
        if apply and not scheduled:
            atomic(marker, s.release["config"])
        success = True
        return totals
    finally:
        elapsed = round(time.monotonic() - start, 3)
        print(json.dumps(dict(totals, apply=apply, success=success, duration=elapsed)), flush=True)
        if apply:
            state.update(duration=elapsed, **totals)
            if success:
                state.update(last_success=int(time.time()), consecutive_failures=0)
            else:
                for key in ("failures_total", "consecutive_failures"):
                    state[key] = state.get(key, 0) + 1
            atomic(path, json.dumps(state))


def samples(s, service, now):
    budget = int(service["environment"]["UPLOAD_BUDGET_MIB"]) << 20
    statement = "SELECT (SELECT coalesce(sum(bytes*greatest(transfers,1)),0) FROM uploads.sessions WHERE NOT cleaned), x.* FROM (" + TOTALS + ") x"
    used, count, pending = map(int, sql(s, statement).split("|"))
    values = dict(quota_bytes=budget, used_bytes=used, free_bytes=max(0, budget-used),
                  usage_ratio=used/budget, pending_sessions=count, pending_bytes=pending)
    path = s.state / "cleanup.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    for key in ("last_success", "duration", "sessions", "bytes", "objects", "skipped",
                "consecutive_failures", "failures_total"):
        values["cleanup_" + key] = report.get(key, 0)
    # Directory blocks include versions and metadata, exclude shared .minio.sys multipart files.
    path = s.state / "staging-size.json"
    size = json.loads(path.read_text()) if path.exists() else {}
    if now - size.get("attempt", 0) >= 3600:
        size["attempt"] = now
        try:
            result = s.compose("exec", "-T", "contract-originals", "du", "-sk",
                               "/originals/contract-staging", timeout=8)
            physical = int(result.split()[0])*1024
            size.update(time=now, physical_bytes=physical, difference_bytes=physical-used)
        except (RuntimeError, ValueError, IndexError):
            pass  # Preserve last good sample and alert independently on its age.
        atomic(path, json.dumps(size))
    for key in ("time", "physical_bytes", "difference_bytes"):
        if key in size:
            values["disk_" + key] = size[key]
    return [f"docpilot_upload_{key} {value}" for key, value in values.items()]
