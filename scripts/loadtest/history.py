"""Independent historical-version proof. Use the real lab's document worker."""

import csv
from hashlib import sha256
from io import StringIO
from uuid import UUID, uuid4

from async_client import batch_submit
from batch import HEADER, confirm, current, make
from lab import fresh_library, query
from probe import call, create, document, key, save, spec, token, wait
from resumable import put
from single import review, stage, submit, verify


def proof(s, receipt, data):
    root = verify(s, receipt, data)
    vid = UUID(receipt["version_id"])
    chunks = query(f"""
        SELECT c.id, v.sha256, c.page, c.source_kind FROM contract_chunks c
        JOIN contract_versions v ON v.id=c.version_id
        WHERE c.version_id='{vid}' AND v.state='ready' ORDER BY c.ordinal LIMIT 1
    """)
    assert len(chunks) == 1 and chunks[0]["sha256"] == sha256(data).hexdigest()
    row = chunks[0]
    hits = call(s, root + "/context/" + row["id"])["items"]
    hit = next(h for h in hits if h["chunk_id"] == row["id"])
    assert hit["text"].strip()
    if row["source_kind"] == "paragraph":
        assert hit["source_anchor"]["paragraph"] >= 1
    else:
        assert hit.get("page") or hit["source_anchor"].get("paragraph")
    return {"receipt": receipt, "original": row["sha256"], "source": hit}


def build(lib, existing):
    files = {}
    stream = StringIO()
    writer = csv.writer(stream)
    header = HEADER + ["group_key", "version_order"]
    writer.writerow(header)
    entries = []
    for i, (group, order, kind) in enumerate(
        [
            ("A", 1, "pdf"),
            ("A", 2, "scan"),
            ("A", 3, "docx"),
            ("B", 1, "docx"),
            ("B", 2, "pdf"),
        ],
        1,
    ):
        data = document(group + str(order), kind)
        row = make(i, uuid4().hex, data, "" if i == 1 else existing, kind)
        if i != 1:
            row.update(
                contract_id="" if group == "A" else existing,
                expected_version_no=order - (group == "A"),
            )
        row.update(group_key=group, version_order=order)
        writer.writerow([row.get(k, "") for k in header])
        files[row["row_key"]] = data
        entries.append({k: row[k] for k in ("filename", "size", "sha256")})
    return {"library_id": lib, "csv": stream.getvalue(), "files": entries}, files


def main():
    s = token("writer")
    lib = fresh_library()
    base = document("existing")
    existing = create(s, lib)
    v1 = submit(s, stage(s, spec(lib, existing, base), base))
    wait(s, existing, v1["version_id"])
    payload, files = build(lib, existing)
    k = key()
    path, b = confirm(s, payload, k)
    ids = ["uploads/" + row["upload_id"] for row in b["items"]]
    assert b["counts"] == {"waiting": 2, "blocked": 3}
    for i, row in enumerate(b["items"]):
        data = files[row["row_key"]]
        if i == 0:
            put(s, ids[i], data, 1)
            call(s, ids[i] + "/complete", "POST")
        else:
            call(s, ids[i] + "/content", "PUT", data=data)
    call(s, ids[1] + "/submit", "POST", status=(409,))
    call(s, ids[4] + "/submit", "POST", status=(409,))
    queued = batch_submit(s, b)
    assert (
        sorted(i["registration"] for i in queued["items"])
        == ["blocked"] * 3 + ["queued"] * 2
    )
    receipts = {}

    def register(i, expected):
        r = submit(s, ids[i])
        assert r["number"] == expected and not r["reused"]
        assert submit(s, ids[i])["version_id"] == r["version_id"]
        receipts[i] = r
        return wait(s, r["contract_id"], r["version_id"])["state"]

    assert register(0, 1) == "ready"
    assert register(1, 2) == "awaiting_review"
    new = receipts[0]["contract_id"]
    assert new != existing and receipts[1]["contract_id"] == new
    assert (
        call(s, "contracts/" + new)["current_version_id"] == receipts[0]["version_id"]
    )
    call(s, ids[2] + "/submit", "POST", status=(409,))
    assert register(3, 2) == "ready" and register(4, 3) == "ready"
    assert receipts[3]["contract_id"] == receipts[4]["contract_id"] == existing
    before = current(s, path)
    assert before["items"][2]["registration"] == "blocked"
    assert before["counts"] == {"ready": 3, "awaiting_review": 1, "blocked": 1}
    call(s, ids[2] + "/submit", "POST", status=(409,))
    review(s, verify(s, receipts[1], files["R002"]))
    wait(s, new, receipts[1]["version_id"])
    assert register(2, 3) == "ready" and receipts[2]["contract_id"] == new
    assert confirm(s, payload, k)[1]["counts"] == {"ready": 5}
    checks = [proof(s, v1, base)]
    for i, uid in enumerate(ids):
        # Replaying historical receipts must work even with a new current version.
        result = submit(s, uid)
        assert result["version_id"] == receipts[i]["version_id"]
        assert result["current"] == (result["number"] == 3)
        checks.append(proof(s, result, files[b["items"][i]["row_key"]]))
    for c in [new, existing]:
        record = call(s, "contracts/" + c)
        assert record["current_version_no"] == record["latest_version_no"] == 3
        assert len(record["versions"]) == 3
    save(
        "history",
        {"before_review": before, "after_review": current(s, path), "versions": checks},
    )
    print("history verified, 2 groups, 6 downloads and source anchors")


if __name__ == "__main__":
    main()
