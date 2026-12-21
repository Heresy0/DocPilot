"""Fixed interactive traffic independent of the measured batch library."""

import time

import requests
from batch import backoff, write
from lab import fresh_library
from probe import create, key, spec, wait
from single import stage, submit


def seed(s, data):
    lib = fresh_library()
    cid = create(s, lib)
    rec = submit(s, stage(s, spec(lib, cid, data, "base.pdf"), data))
    assert wait(s, cid, rec["version_id"])["state"] == "ready"
    return lib, cid, rec, data


def interact(s, folder, mode, sample, event=None, count=20):
    lib, cid, rec, data = sample
    if event is not None:
        assert event.wait(120)
    rows = []
    started = time.perf_counter()
    for i in range(count):
        # Two reads in the shared 30/minute budget. Leave headroom for variance.
        due = started + 5 * i
        time.sleep(max(0, due - time.perf_counter()))
        lag = time.perf_counter() - due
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
                "single",
                "uploads",
                {"headers": key(), "json": spec(lib, cid, data, "base.pdf", no=1)},
            ),
        ]:
            start = time.time()
            attempts = []
            trace = []
            begin = time.perf_counter()
            try:
                r = backoff(
                    s, path, "POST" if args else "GET", attempts, trace=trace, **args
                )
                if name == "single" and r.ok:
                    up = "uploads/" + r.json()["id"]
                    r = backoff(
                        s, up + "/content", "PUT", attempts, trace=trace, data=data
                    )
                    if r.ok:
                        r = backoff(s, up + "/submit", "POST", attempts, trace=trace)
                        if r.ok:
                            row = r.json()["receipt"]
                            assert (
                                row["reused"]
                                and row["version_id"] == rec["version_id"]
                                and row["task_id"] == rec["task_id"]
                            )
                if name in ("search", "compare") and r.ok:
                    assert r.json()["rows"][0]["version_id"] == rec["version_id"]
                status = r.status_code
            except (requests.Timeout, TimeoutError):
                status = "timeout"
            except requests.RequestException:
                status = "error"
            rows.append(
                {
                    "name": name,
                    "start": start,
                    "elapsed": time.perf_counter() - begin,
                    "cycle": i + 1,
                    "attempt_trace": trace,
                    "status": status,
                    "attempts": attempts,
                    "lag": lag,
                }
            )
        write(folder, mode, rows)
    assert len(rows) == count * 4
    print(
        mode,
        len(rows),
        "429s",
        sum(r["attempts"].count(429) for r in rows),
        "failures",
        sum(r["status"] not in (200, 201, 202) for r in rows),
        flush=True,
    )
