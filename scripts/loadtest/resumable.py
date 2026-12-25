"""Multipart recovery and asynchronous dispatch probes for lab.py's project."""

import csv
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import StringIO
from uuid import UUID, uuid4

from async_client import accepted, batch_submit
from async_client import grant as authorize
from batch import confirm, make, manifest
from lab import fresh_library, query, run, sql, wait_uploads
from permissions import grant, redact
from probe import WEB, call, create, document, key, save, spec, token
from single import submit, verify

PART = 5 << 20


def reserve(s, lib, data):
    cid = create(s, lib)
    u = call(s, "uploads", "POST", json=spec(lib, cid, data), headers=key())
    return "uploads/" + u["id"]


def put(s, path, data, n, status=200, digest=None):
    start = (n - 1) * PART
    chunk = data[start : start + PART]
    headers = {
        "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
        "X-Part-SHA256": digest or sha256(chunk).hexdigest(),
    }
    result = call(
        s, f"{path}/parts/{n}", "PUT", data=chunk, headers=headers, status=(status,)
    )
    if status == 200:
        assert result == {
            "number": n,
            "start": start,
            "size": len(chunk),
            "sha256": sha256(chunk).hexdigest(),
        }


def parts(s, path):
    result = call(s, path + "/parts")
    assert set(result) == {"state", "parts", "missing", "part_bytes", "size", "sha256"}
    assert result["part_bytes"] == PART
    return result


def drop_pin(s, path, data):
    # Fail after MinIO has committed but before PostgreSQL stores the version.
    # The primary must remember a merge, never a successful stage.
    uid = UUID(path.split("/")[1])
    put(s, path, data, 1)
    sql(f"""
        CREATE OR REPLACE FUNCTION uploads.lab_drop_pin() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic pin write failure'; END $$;
        CREATE TRIGGER lab_pin BEFORE UPDATE OF merged_version ON uploads.sessions
        FOR EACH ROW WHEN (new.id='{uid}' AND new.merged_version IS NOT NULL)
        EXECUTE FUNCTION uploads.lab_drop_pin();
    """)
    try:
        call(s, path + "/complete", "POST", status=(503,))
        assert (
            sql(
                f"SELECT state||':'||(merged_version IS NULL)::text FROM uploads.sessions WHERE id='{uid}'"
            )
            == "merging:true"
        )
    finally:
        sql(
            "DROP TRIGGER IF EXISTS lab_pin ON uploads.sessions; DROP FUNCTION IF EXISTS uploads.lab_drop_pin();"
        )
    assert parts(s, path)["state"] == "merging"
    retry = call(s, path + "/complete", "POST")
    assert retry["state"] == "staged" and retry["sha256"] == sha256(data).hexdigest()
    assert call(s, path + "/complete", "POST")["sha256"] == retry["sha256"]
    return retry["id"]


def rejection(s, lib, data):
    # A caller presenting slices from another same-length file cannot stage it.
    bad = reserve(s, lib, data)
    put(s, bad, data[:-1] + b"X", 1)
    call(s, bad + "/complete", "POST", status=(422,))
    assert call(s, bad)["state"] == "rejected"
    call(s, bad + "/submit", "POST", status=(409,))
    return bad


def cancel_race(s, lib, data):
    path = reserve(s, lib, data)
    put(s, path, data, 1)
    staged = call(s, path + "/complete", "POST")
    payload = {"delegation_id": authorize(s, path, staged["sha256"])}
    uid = UUID(path.split("/")[1])
    with ThreadPoolExecutor(2) as pool:
        submitted = pool.submit(
            s.post, WEB + "/api/" + path + "/dispatch", json=payload, timeout=60
        )
        cancel = call(s, path + "/cancel", "POST")
        response = submitted.result()
        assert response.status_code in (202, 409)
    current = call(s, path)
    assert current["state"] == cancel["state"]
    if current["state"] == "accepted":
        assert current["receipt"]["version_id"] == submit(s, path)["version_id"]
        verify(s, current["receipt"], data)
    else:
        assert current["state"] == "cancelled" and not current.get("receipt")
        call(s, path + "/dispatch", "POST", status=(409,), json=payload)
        assert (
            sql(
                f"SELECT count(*) FROM uploads.sessions WHERE id='{uid}' AND receipt IS NOT NULL"
            )
            == "0"
        )
    return current["state"]


def controls(s, lib, uid, data):
    rows = [make(i, uuid4().hex, data) for i in range(1, 4)]
    rows[2]["filename"] = "=1+2.pdf"
    rows[2]["row_key"] = "-r3"
    path, b = confirm(s, manifest(lib, rows), key())
    u, v, w = ["uploads/" + it["upload_id"] for it in b["items"]]
    put(s, u, data, 1)
    paused = call(s, path + "/pause", "POST")
    assert paused["status"] == "paused"
    call(s, u + "/complete", "POST", status=(409,))
    put(s, v, data, 1, 409)
    call(s, path + "/resume", "POST")
    call(s, u + "/complete", "POST")
    batch_submit(s, b, [b["items"][0]])
    receipt = accepted(s, u)
    call(s, w + "/content", "PUT", data=b"x" * len(data), status=(422,))
    report = WEB + "/api/" + path + "/failures.csv"
    result = s.get(report, timeout=20)
    report_rows = list(csv.reader(StringIO(result.content.decode("utf-8-sig"))))
    assert len(report_rows) == 2 and report_rows[1][:3] == [
        "'-r3",
        "'=1+2.pdf",
        "invalid_content",
    ]
    try:
        grant(uid, lib, "viewer")
        redact(s, path + "/failures.csv")
    finally:
        grant(uid, lib, "admin")
    cancelled = call(s, path + "/cancel", "POST")
    assert cancelled["status"] == "cancelled" and cancelled["registered"] == 1
    assert call(s, v)["state"] == "cancelled"
    call(s, path + "/resume", "POST", status=(409,))
    assert submit(s, u)["version_id"] == receipt["version_id"]
    return {"path": path, "csv": report_rows, "cancelled": cancelled["counts"]}


def main():
    s, peer = token("writer"), token("peer")
    lib = fresh_library()
    uid = sql("SELECT id FROM users WHERE name='writer'")
    small = document("resume")
    data = small + bytes(2 * PART)
    path = reserve(s, lib, data)
    assert parts(s, path)["missing"] == [1, 2, 3]
    put(s, path, data, 3)
    put(s, path, data, 1, 422, "0" * 64)
    put(s, path, data, 1)
    put(s, path, data, 1)
    put(s, path, data[:-1] + b"a", 3, 409)
    call(s, path + "/content", "PUT", data=data, status=(409,))
    call(s, path + "/complete", "POST", status=(409,))
    before = parts(s, path)
    assert before["missing"] == [2]
    redact(peer, path + "/parts")
    try:
        grant(uid, lib, "viewer")
        redact(s, path + "/parts")
        put(s, path, data, 2, 404)
        redact(s, path + "/complete", "POST")
    finally:
        grant(uid, lib, "admin")
    run(["stop", "uploads"])
    run(["start", "uploads"])
    wait_uploads()
    s = token("writer")
    assert parts(s, path) == before
    put(s, path, data, 2)
    assert parts(s, path)["missing"] == []
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(
                lambda _: (
                    s.post(WEB + "/api/" + path + "/complete", timeout=90).status_code
                ),
                range(2),
            )
        )
    assert 200 in replies and set(replies) <= {200, 409, 429}
    staged = call(s, path + "/complete", "POST")
    assert staged["sha256"] == sha256(data).hexdigest() and staged["state"] == "staged"
    receipt = submit(s, path)
    assert call(s, path + "/cancel", "POST")["state"] == "accepted"
    verify(s, receipt, data)
    record = query(f"""SELECT state,transfers,merged_version=version_id AS pinned,sha,
        (SELECT count(*) FROM uploads.parts p WHERE p.session_id=s.id) AS parts FROM uploads.sessions s WHERE id='{UUID(staged["id"])}'""")[
        0
    ]
    assert record["transfers"] == 1 and record["parts"] == 3 and record["pinned"]
    save(
        "resume-large",
        {
            "path": path,
            "before": before,
            "retransmitted": PART,
            "merge_http": replies,
            "record": record,
        },
    )
    recovered = drop_pin(s, reserve(s, lib, small), small)
    rejected = rejection(s, lib, small)
    races = [cancel_race(s, lib, small) for _ in range(3)]
    result = controls(s, lib, uid, small)
    save(
        "resume-faults",
        {
            "pin_recovered": recovered,
            "wrong_content": rejected,
            "cancel_races": races,
            "controls": result,
        },
    )
    expired = reserve(s, lib, small)
    put(s, expired, small, 1)
    sid = UUID(expired.split("/")[1])
    sql(
        f"UPDATE uploads.sessions SET expires=now()-interval '1 minute',changed=now()-interval '6 minutes' WHERE id='{sid}'"
    )
    call(s, expired + "/complete", "POST", status=(409,))
    call(s, expired + "/parts", status=(409,))
    assert call(s, expired)["transfer"] == "expired"
    save("resume-expired", {"id": str(sid), "state": "expired"})


if __name__ == "__main__":
    main()
