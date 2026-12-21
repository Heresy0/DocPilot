"""Read-only, file-by-file verification of a completed performance trial."""

import argparse
import csv
import io
import json
import time
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from async_benchmark import list_ids
from batch import read
from lab import LAB, query, sql


def audit(folder):
    assert folder.parent.resolve() == LAB.resolve()
    cfg = read(folder, "config")
    assert cfg["mode"] in ("mixed", "backlog")
    n = 10 if cfg["mode"] == "backlog" else cfg["rounds"]
    expected = {}
    for i in range(n):
        entry = read(folder, f"manifest-{i}")
        payload = entry["payload"]
        files = {r["filename"]: r for r in payload["files"]}
        assert payload["library_id"] == cfg["library"] and len(files) == 100
        for line in csv.DictReader(io.StringIO(payload["csv"])):
            f = files[line["filename"]]
            expected[(entry["id"], line["row_key"])] = (
                line["number"],
                line["filename"],
                f["size"],
                f["sha256"],
            )
    assert len(expected) == n * 100
    bids = list_ids(sorted({batch for batch, _ in expected}))
    lib = UUID(cfg["library"])
    has_shared = sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t"
    imports = "uploads.import_events" if has_shared else "uploads.outbox"
    docs = "uploads.document_events" if has_shared else "public.contract_outbox"
    rows = query(f"""SELECT i.batch,i.row_key,d.session_id,d.event_id,v.contract_id,v.id AS version_id,t.id AS task_id,
      c.number, v.filename,v.size_bytes,v.sha256,
      (SELECT count(*) FROM {imports} x WHERE x.session_id=d.session_id) AS imports,
      (SELECT count(*) FROM {docs} x WHERE x.task_id=t.id) AS documents,
      (SELECT count(*) FROM contract_audit a WHERE a.version_id=v.id AND a.action='contract.version_uploaded') AS audit,
      (SELECT count(*) FROM contract_audit a WHERE a.contract_id=c.id AND a.action='contract.created') AS created,
      EXISTS(SELECT 1 FROM {docs} x WHERE x.task_id=t.id AND x.published_at IS NOT NULL) AS delivered,
      d.generation=1 AND d.execution=1 AND d.state='accepted' AND d.item_revision=i.revision
        AND u.request_key='batch:'||u.id::text AND u.state='accepted' AND u.formal_version IS NOT NULL
        AND u.sha=v.sha256 AND v.size_bytes=u.bytes AND u.tenant=v.tenant_id AND v.number=1
        AND c.current_version_id=v.id AND c.latest_version_no=v.number AND v.state='ready'
        AND t.status='succeeded' AND t.version_id=v.id AND e.published_at IS NOT NULL AS verified
      FROM uploads.items i JOIN uploads.dispatches d ON d.session_id=i.session_id
      JOIN {imports} e ON d.event_id=e.event_id AND e.session_id=d.session_id
      JOIN uploads.sessions u ON u.id=d.session_id JOIN contract_versions v ON v.id=(u.receipt->>'version_id')::uuid
      JOIN contracts c ON c.id=v.contract_id JOIN contract_tasks t ON t.id=(u.receipt->>'task_id')::uuid
      WHERE d.batch=i.batch AND i.batch IN ({bids}) AND v.knowledge_base_id='{lib}' ORDER BY i.batch,i.ordinal""")
    name = LAB / f"async-ledger-{cfg['mode']}-{time.time_ns()}.json"
    name.write_text(json.dumps({"source": folder.name, "rows": rows}, indent=2), "utf8")
    assert len(rows) == len(expected)
    assert set(expected) == {(r["batch"], r["row_key"]) for r in rows}
    for r in rows:
        assert expected[(r["batch"], r["row_key"])] == (
            r["number"],
            r["filename"],
            r["size_bytes"],
            r["sha256"],
        )
        assert r["delivered"] and r["verified"]
        assert r["audit"] == r["created"] == r["imports"] == r["documents"] == 1
    for attr in ("session_id", "event_id", "contract_id", "version_id", "task_id"):
        assert len({r[attr] for r in rows}) == len(expected)
    assert int(
        sql(f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'")
    ) == len(rows)
    # Compare processing times without conflating the queue with CPU work.
    stages = query(f"""SELECT r.stage,r.status,count(*) AS n,
      round(avg(extract(epoch FROM r.finished_at-r.started_at))::numeric*1000,3) AS mean_ms,
      round(percentile_disc(0.95) WITHIN GROUP (order by extract(epoch FROM r.finished_at-r.started_at))::numeric*1000,3) AS p95_ms
      FROM contract_stage_runs r JOIN contract_tasks t ON t.id=r.task_id JOIN contract_versions v ON v.id=t.version_id
      WHERE v.knowledge_base_id='{lib}' GROUP BY r.stage,r.status ORDER BY r.stage,r.status""")
    print("stage_times", stages)
    # Keep the per-row business evidence even when the primary wall clock
    # stepped backwards between the claim and confirmation. Report both
    # sources and fail strictly on any earlier timestamp.
    if "flow" in cfg:
        timing = {}
        for source, col, selector in (
            (imports, "session_id", "import_writer"),
            (docs, "task_id", "document_writer"),
        ):
            keys = ",".join(f"'{UUID(r[col])}'" for r in rows)
            shared = cfg["flow"][selector] == "shared"
            timing[source] = query(f"""SELECT count(*) AS total,
                 count(*) FILTER (WHERE shared={shared} AND published_at IS NOT NULL
                    AND lease_until IS NULL AND isolated_at IS NULL) AS settled,
                 count(*) FILTER (WHERE published_at<available_at) AS earlier
                 FROM {source} WHERE {col} IN ({keys})""")[0]
        print(name.name, len(rows), "business rows matched", timing, flush=True)
        assert all(v["total"] == v["settled"] == len(expected) for v in timing.values())
        assert not any(v["earlier"] for v in timing.values()), timing
    print(
        name.name,
        len(rows),
        "verified across manifests, receipts, hashes, tasks, events, audits and published pointers",
        sha256(name.read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folders", type=Path, nargs="+")
    for folder in p.parse_args().folders:
        audit(folder)
