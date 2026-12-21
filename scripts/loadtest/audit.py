"""Read-only reconciliation, plus an explicitly selected single revision exercise."""

import sys
from hashlib import sha256
from uuid import UUID

from async_client import batch_submit
from batch import LAB, call, current, document, read, submit, token, verify, wait, write
from lab import query, sql
from permissions import grant, redact


def revoked(s, folder, comparison, proof):
    lib = str(UUID(read(folder, "request")["payload"]["library_id"]))
    uid = sql("SELECT id FROM users WHERE name='writer'")
    assert (
        sql(f"SELECT visibility='restricted' FROM knowledge_bases WHERE id='{lib}'")
        == "t"
    )
    path = read(folder, "batch")["path"]
    review = "contract-query-traces/" + str(UUID(comparison["trace_id"])) + "/review"
    assert call(s, review)["documents"]
    try:
        sql(
            f"DELETE FROM knowledge_base_user_grants WHERE knowledge_base_id='{lib}' AND user_id='{UUID(uid)}'"
        )
        call(s, review, status=(404,))
        rows = call(s, "contract-query-traces")
        assert all(item["id"] != comparison["trace_id"] for item in rows["items"])
        call(s, proof["root"] + "/file", status=(404,))
        redact(s, path)
        redact(s, path + "/items")
        redact(s, "uploads/" + proof["upload"])
        assert all(row["id"] != path.split("/")[1] for row in call(s, "imports"))
        result = {
            "review": 404,
            "file": 404,
            "batch": 404,
            "session": 404,
            "visible": False,
        }
    finally:
        grant(uid, lib, "admin")
    assert call(s, review)["documents"]
    write(folder, "withdraw", dict(result, restored=True))


def check(s, folder):
    verified = read(folder, "verified")
    ids = ",".join("'" + str(UUID(v["upload"])) + "'" for v in verified)
    rows = sql(f"""
        select r.id,v.sha256,v.id,c.id,c.page,c.source_kind,
               (select count(*) from uploads.document_events o where o.task_id=t.id),
               (select max(finished_at) from contract_stage_runs where task_id=t.id),
               r.accepted_at,v.size_bytes,v.created_at,t.available_at,r.formal_version IS NOT NULL,r.receipt->>'task_id',r.receipt->>'contract_id'
        from uploads.sessions r join contract_versions v on (r.receipt->>'version_id')::uuid=v.id
        join contract_tasks t on t.id=(r.receipt->>'task_id')::uuid and t.version_id=v.id
        join contracts k on k.id=v.contract_id and k.current_version_id=v.id
        join lateral (select * from contract_chunks x where x.version_id=v.id order by ordinal limit 1) c on true
        where r.state='accepted' and v.state='ready' and t.status='succeeded' and r.sha=v.sha256 and v.tenant_id=r.tenant and r.id in ({ids})""")
    records = {k: r for k, *r in [line.split("|") for line in rows.splitlines()]}
    assert len(records) == 95
    assert sum(int(r[5]) for r in records.values()) == 100
    sources = []
    for v, expected in zip(verified, read(folder, "expected")):
        r = records[v["upload"]]
        assert r[0] == expected["sha256"] and r[1] == v["receipt"]["version_id"]
        assert int(r[5]) == (2 if expected["category"] == "scan" else 1)
        assert (r[11] == "t") == (not v["receipt"]["reused"])
        assert r[12:] == [v["receipt"]["task_id"], v["receipt"]["contract_id"]]
        context = call(s, v["root"] + "/context/" + r[2])
        hit = next(h for h in context["items"] if h["chunk_id"] == r[2])
        assert hit["text"].strip()
        if expected["location"] == "page":
            assert hit["page"] >= 1
        else:
            assert hit["source_anchor"]["paragraph"] >= 1
        sources.append(hit)
    write(folder, "sql", records)
    write(folder, "sources", sources)
    print(
        "95 visible contexts, 95 initial events including 5 historical, 5 review events"
    )
    ids = [v["receipt"]["contract_id"] for v in verified[:3]]
    comparison = call(
        s,
        "contracts/compare",
        "POST",
        json={
            "question": "比较付款期限和违约责任",
            "contract_ids": ids,
            "party": "星禾合成有限公司",
        },
    )
    write(folder, "comparison", comparison)
    assert len(comparison["rows"]) == 3
    for row in comparison["rows"]:
        ref = verified[ids.index(row["contract_id"])]
        assert row["version_id"] == ref["receipt"]["version_id"]
        i = ids.index(row["contract_id"])
        topics = {t["topic"]: t for t in row["topics"]}
        assert set(topics) == {"payment", "breach"}
        assert topics["payment"]["status"] == "evidence"
        assert str([30, 15, 10][i]) + "日" in topics["payment"]["summary"]["text"]
        if i == 1:
            assert "验收合格且收到发票" in topics["payment"]["summary"]["text"]
        assert topics["breach"]["status"] == (
            "insufficient_evidence" if i == 2 else "evidence"
        )
        for topic in row["topics"]:
            assert all(v["page"] == 1 for v in topic["evidence"])
            print(
                ids.index(row["contract_id"]) + 1,
                topic["topic"],
                topic["status"],
                [v["page"] for v in topic["evidence"]],
            )

    revoked(s, folder, comparison, verified[0])
    print("real history withdrawal and restoration passed")


def fix(s, folder):
    path = read(folder, "batch")["path"]
    before = current(s, path)
    assert before["counts"] == {"ready": 95, "failed": 5}
    row = before["items"][95]
    data = document(96, "docx")
    file = {
        "filename": row["spec"]["filename"],
        "size": len(data),
        "sha256": sha256(data).hexdigest(),
    }
    url = path + "/items/R096/retry"
    new = call(s, url, "POST", json={"revision": 1, "file": file})
    assert new["revision"] == 2 and row["upload_id"] != new["upload_id"]
    call(s, url, "POST", json={"revision": 1, "file": file}, status=(409,))
    old = "uploads/" + row["upload_id"]
    call(s, old + "/submit", "POST", status=(409,))
    call(s, old + "/content", "PUT", data=data, status=(409,))
    up = "uploads/" + new["upload_id"]
    call(s, up + "/content", "PUT", data=data)
    batch_submit(s, current(s, path), [new])
    result = submit(s, up)
    wait(s, result["contract_id"], result["version_id"])
    verify(s, result, data)
    after = current(s, path)
    assert after["counts"] == {"ready": 96, "failed": 4}
    assert [i for i in range(100) if before["items"][i] != after["items"][i]] == [95]
    write(folder, "correction", after)
    print("revision 2 only R096 changed")


def events(folder, shared=None):
    """Reconcile the original attempts, including a subsequently replaced row."""
    items = read(folder, "after")["items"]
    ids = ",".join("'" + str(UUID(it["upload_id"])) + "'" for it in items)
    data = query(f"""SELECT u.id,u.state,u.sha,u.bytes,u.batch_revision,
      u.request_key='batch:'||u.id::text AS stable_key,
      u.formal_version IS NOT NULL AS pinned, u.candidate IS NOT NULL AS candidate,
      t.id AS task, v.id AS version, v.contract_id AS contract,
      v.tenant_id=u.tenant AND v.knowledge_base_id::text=u.spec->'target'->>'library_id'
        AND v.sha256=u.sha AND v.size_bytes=u.bytes AS consistent,
      (SELECT json_agg(json_build_object('event',o.id,'kind',o.kind,
           'published',o.published_at IS NOT NULL,'initial_here',o.available_at=u.accepted_at,
             'shared',o.shared,'on_time',o.published_at>=o.available_at)
           ORDER BY o.available_at,o.id)
         FROM uploads.document_events o WHERE o.task_id=t.id) AS events
      FROM uploads.sessions u LEFT JOIN public.contract_tasks t ON t.id=(u.receipt->>'task_id')::uuid
      LEFT JOIN public.contract_versions v ON v.id=t.version_id WHERE u.id IN ({ids})""")
    by_id = {r["id"]: r for r in data}
    assert len(by_id) == len(items) == 100
    evidence = []
    seen = set()
    totals = {"initial": 0, "review": 0, "historical": 0, "rejected": 0}
    for it, row in zip(items, read(folder, "expected"), strict=True):
        r = by_id[it["upload_id"]]
        assert r["stable_key"] and r["batch_revision"] == it["revision"] == 1
        assert r["sha"] == row["sha256"] and r["bytes"] == row["size"]
        evidence.append({"key": it["row_key"], **r})
        if row["category"] == "reject":
            assert r["state"] == "rejected" and not r["events"] and not r["candidate"]
            totals["rejected"] += 1
            continue
        rec = it["receipt"]
        assert r["state"] == "accepted" and r["consistent"]
        assert r["task"] == rec["task_id"] and r["version"] == rec["version_id"]
        assert r["contract"] == rec["contract_id"] and r["pinned"] != rec["reused"]
        assert len(r["events"]) == (2 if row["category"] == "scan" else 1)
        assert sum(e["initial_here"] for e in r["events"]) == int(not rec["reused"])
        for e in r["events"]:
            assert e["kind"] == "index" and e["published"] and e["on_time"]
            assert shared is None or e["shared"] == shared
            event = UUID(e["event"])
            assert event not in seen
            seen.add(event)
            totals[
                "historical"
                if rec["reused"]
                else "initial"
                if e["initial_here"]
                else "review"
            ] += 1
    assert totals == {"initial": 90, "review": 5, "historical": 5, "rejected": 5}
    write(folder, "event-check", {"counts": totals, "items": evidence})
    print("verified event IDs, single operation keys and revisions", totals)


if __name__ == "__main__":
    sample = (LAB / sys.argv[2]).resolve()
    assert sample.parent == LAB.resolve() and sample.name.startswith(
        ("hundred-", "trial-", "mixed-")
    )
    if sys.argv[1] == "events":
        events(sample)
    else:
        {"fix": fix, "check": check}[sys.argv[1]](token("writer"), sample)
