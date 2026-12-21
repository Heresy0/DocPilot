"""Read-only per-source publication and original inventory for a quiescent lab."""

import json
import time
from collections import Counter

from async_drill import depths
from lab import PROJECT, query, run, sql
from probe import save
from recovery import inventory


def events():
    shared = sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t"
    sources = """SELECT 'uploads.outbox' AS src,kind,event_id,published_at,available_at,lease_until,isolated_at FROM uploads.outbox
                 UNION ALL SELECT 'contract_outbox','document',id,published_at,available_at,NULL,NULL FROM public.contract_outbox"""
    if shared:
        sources += " UNION ALL SELECT 'outbox_events',event_type,event_id,published_at,available_at,lease_until,isolated_at FROM public.outbox_events"
    rows = query(f"""WITH events AS ({sources}) SELECT src,kind,count(*) AS total,
                count(published_at) AS sent, count(lease_until) AS leased, count(isolated_at) AS isolated,
                count(*) FILTER(WHERE published_at IS NULL AND isolated_at IS NULL AND available_at<=now()) AS due,
                count(*) FILTER(WHERE published_at IS NULL AND isolated_at IS NULL AND available_at>now()) AS future
                FROM events GROUP BY src,kind ORDER BY src,kind""")
    pending = query(f"""WITH events AS ({sources}) SELECT src,kind,event_id,available_at,isolated_at,lease_until FROM events
                 WHERE published_at IS NULL OR lease_until IS NOT NULL ORDER BY src,kind,event_id""")
    duplicates = sql(
        f"WITH events AS ({sources}) SELECT count(*)-count(DISTINCT event_id) FROM events"
    )
    return {"sources": rows, "pending": pending, "duplicate_ids": int(duplicates)}


def check():
    assert PROJECT == "dp-async-f6b8572"
    assert (
        sql("""SELECT current_database()='contracts' AND mode='async' AND document_owner='go'
                 AND NOT EXISTS (SELECT FROM pg_trigger WHERE tgname LIKE 'lab_%')
                 AND NOT EXISTS (SELECT FROM uploads.dispatches WHERE state NOT IN ('stopped','accepted','dead'))
                 AND NOT EXISTS (SELECT FROM contract_tasks WHERE status IN ('queued','running'))
                 FROM uploads.writer,uploads.flow""")
        == "t"
    )
    start = time.monotonic()
    summary = events()
    summary["queues"] = depths()
    summary["dispatches"] = query(
        """SELECT kind,state,reason,count(*) AS n FROM uploads.dispatches GROUP BY kind,state,reason ORDER BY kind,state,reason"""
    )
    summary["tasks"] = query(
        "SELECT status,count(*) AS n FROM contract_tasks GROUP BY status ORDER BY status"
    )
    summary["candidates"] = (
        query("""SELECT s.id AS session,s.state,c.attempt,c.verified IS NOT NULL AS verified,
        coalesce(d.reason,'') AS reason FROM uploads.sessions s JOIN uploads.candidates c ON c.session_id=s.id
        LEFT JOIN uploads.dispatches d ON d.session_id=s.id
        WHERE NOT EXISTS (SELECT 1 FROM public.contract_versions v WHERE v.object_key=c.object_key)
        ORDER BY s.id""")
    )
    save("publication-audit", summary)
    print(summary["sources"], summary["tasks"], flush=True)
    assert summary["duplicate_ids"] == 0
    assert all(x["isolated_at"] and not x["lease_until"] for x in summary["pending"])
    assert all(
        not r["ready"] for q, r in summary["queues"].items() if not q.endswith(".dead")
    )
    gov = inventory()
    save("originals-go", gov)
    differences = Counter(x["kind"] for x in gov["differences"])
    print({k: v for k, v in gov.items() if k != "differences"}, differences, flush=True)
    py = json.loads(
        run(
            [
                "exec",
                "-T",
                "api",
                "python",
                "-m",
                "backend.app.contracts",
                "originals",
                "--mode",
                "check",
            ],
            capture=True,
        )
    )
    save("originals-python", py)
    print(py, "elapsed seconds", round(time.monotonic() - start, 3), flush=True)
    assert (
        gov["versions"] == gov["verified"] == py["scanned"] == py["verified"]
        and py["errors"] == 0
    )
    candidates = {row["session"]: row for row in summary["candidates"]}
    assert all(
        row["kind"]
        in {
            "check_quarantined",
            "deferred_formal",
            "deferred_local",
            "unreferenced_local",
            "unreferenced_formal",
        }
        and row.get("session") in candidates
        for row in gov["differences"]
    )
    assert len({row["session"] for row in gov["differences"]}) == len(candidates)
    assert (
        gov["local"]
        == gov["versions"]
        + differences["deferred_local"]
        + differences["unreferenced_local"]
    )
    assert (
        gov["formal"]
        == gov["versions"]
        + differences["deferred_formal"]
        + differences["unreferenced_formal"]
    )
    print(
        "unregistered candidates",
        Counter(x["state"] for x in candidates.values()),
        "all references matched",
    )


if __name__ == "__main__":
    check()
