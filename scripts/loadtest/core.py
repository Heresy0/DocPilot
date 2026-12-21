"""Direct Executor coverage with the API role, real identities, and no submit handler."""

import json
from uuid import uuid4

from async_client import batch_submit, rejected
from batch import current, make
from batch_faults import prepare
from lab import LAB, fresh_library, run, sql
from measure import counts
from permissions import grant
from probe import call, create, document, save, spec, token, wait
from single import stage, submit, verify


def execute(s, *cases):
    path = (LAB / "core-test").resolve()
    assert path.is_file()
    payload = {
        "Token": s.headers["Authorization"].split(" ", 1)[1],
        "Cases": [{"ID": up.split("/")[1]} for up in cases],
    }
    run(
        [
            "run",
            "--no-deps",
            "--rm",
            "-T",
            "-v",
            path.as_posix() + ":/core-test:ro",
            "-e",
            "DOC_PILOT_EXECUTION_LAB=1",
            "--entrypoint",
            "/core-test",
            "uploads",
            "-test.run",
            "^TestIsolatedExecution$",
            "-test.timeout",
            "90s",
            "-test.v",
        ],
        stdin=json.dumps(payload),
    )


def main():
    s = token("writer")
    lib = fresh_library()
    data = document("direct")
    cid = create(s, lib)
    one = stage(s, spec(lib, cid, data), data)
    path, two = prepare(s, lib, make(1, uuid4().hex, data), data)
    original = counts(lib)
    execute(token("peer"), one, two)
    uid = sql("SELECT id FROM users WHERE name='writer'")
    try:
        grant(uid, lib, "viewer")
        execute(s, one, two)
    finally:
        grant(uid, lib, "admin")
    assert counts(lib) == original
    execute(s, one, two)
    assert counts(lib) == original
    batch_submit(s, current(s, path))
    for up in (one, two):
        record = submit(s, up)
        assert wait(s, record["contract_id"], record["version_id"])["state"] == "ready"
        verify(s, record, data)
    assert current(s, path)["counts"] == {"ready": 1}
    same = stage(s, spec(lib, cid, data, no=1), data)
    invalid = b"PK\x03\x04invalid content"
    name = uuid4().hex
    path, old = prepare(s, lib, make(1, name, invalid, kind="reject"), invalid)
    batch_submit(s, current(s, path))
    rejected(s, old, 422)
    fixed = document("fixed", "docx")
    item = call(
        s,
        path + "/items/R001/retry",
        "POST",
        json={"revision": 1, "file": {"filename": "case-1.docx", "size": len(fixed)}},
    )
    assert item["revision"] == 2
    up = "uploads/" + item["upload_id"]
    call(s, up + "/content", "PUT", data=fixed)
    execute(s, same, old, up)
    assert submit(s, same)["reused"]
    batch_submit(s, current(s, path))
    rec = submit(s, up)
    assert wait(s, rec["contract_id"], rec["version_id"])["state"] == "ready"
    verify(s, rec, fixed)
    after = counts(lib)
    assert all(
        after[k] == 3
        for k in ("contracts", "versions", "tasks", "events", "audits", "ready")
    )
    assert (
        after["reused"] == 1 and after["receipts"] == 4 and after["old_receipts"] == 0
    )
    save("direct-core", {"before": original, "after": after})
    print(
        "denied direct executor, verified worker: single, batch, stale revision, revoke, lost result and reuse passed"
    )


if __name__ == "__main__":
    main()
