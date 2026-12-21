"""Real SIGKILL after archive, unacked delivery, late generation and stale repair."""

import json
from uuid import UUID

from async_client import batch_submit, rejected
from async_drill import Op, control, expect, mq, once
from batch import current
from lab import LAB, fresh_library, query, run, sql
from probe import call, document, save, token


def redelivery(s):
    control("upload-worker", "stop")
    try:
        ops = [Op(s, k) for k in ("single", "batch")]
        for op in ops:
            op.action()
        binary = (LAB / "unacked-test").resolve()
        assert binary.is_file()
        run(
            [
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-e",
                "DOCPILOT_ISOLATED_WORKER=1",
                "-v",
                binary.as_posix() + ":/lab-test:ro",
                "--entrypoint",
                "/lab-test",
                "upload-worker",
                "-test.v",
                "-test.run",
                "^TestIsolatedUnacked$",
                "-test.timeout",
                "80s",
            ],
            stdin=json.dumps({op.kind: op.sid for op in ops}),
        )
    finally:
        control("upload-worker", "start")
    save("commit-no-ack", [{"after": op.done(), "effects": once(op)} for op in ops])


def crash(s, kill):
    op = Op(s, "single" if kill else "batch")
    op.delay(True, "verified", 8)
    stopped = False
    try:
        op.action()
        op.sleeping()
        running = op.db()
        assert (
            running["candidate"]
            and running["execution"] == 1
            and not running["receipt"]
        )
        first = op.envelope()
        if kill:
            control("upload-worker", "kill")
            stopped = True
            run(["run", "--rm", "--no-deps", "-T", "cleanup", "--apply"])
            assert not op.db()["cleaned"]
        # Only shorten the clock for this case. Keep the operation, candidate,
        # generation, object versions and all original outbox events intact.
        sql(
            f"UPDATE uploads.dispatches SET lease_until=clock_timestamp()-interval '1 second' WHERE session_id='{op.sid}' AND state='running'"
        )
        if not kill:
            expect(
                f"SELECT generation=2 AND execution=1 FROM uploads.dispatches WHERE session_id='{op.sid}'",
                8,
            )
    finally:
        op.delay(False, "verified")
        if stopped:
            control("upload-worker", "start")
    after = op.done()
    assert after["generation"] == after["execution"] == 2
    assert after["candidate"] == running["candidate"] and after["formal_version"]
    mq([first])
    assert op.db()["execution"] == 2
    save(
        "worker-" + ("crash" if kill else "late"),
        {"before": running, "after": after, "effects": once(op)},
    )


def corrected(s):
    from hashlib import sha256

    lib = fresh_library()
    # A malformed DOCX is rejected by the archive reader, after dispatch.
    # This probe builds that format explicitly because header-only PDFs may pass.
    from uuid import uuid4

    from batch import confirm, make, manifest
    from probe import key

    bad = b"PK\x03\x04invalid content"
    path, b = confirm(
        s, manifest(lib, [make(1, uuid4().hex, bad, kind="reject")]), key()
    )
    old = b["items"][0]
    sid = UUID(old["upload_id"])
    call(s, f"uploads/{sid}/content", "PUT", data=bad)
    batch_submit(s, b)
    rejected(s, f"uploads/{sid}", 422)
    event = query(
        f"SELECT event_id,generation FROM uploads.dispatches WHERE session_id='{sid}'"
    )[0]
    good = document("replacement", "docx")
    row = call(
        s,
        path + "/items/R001/retry",
        "POST",
        json={
            "revision": 1,
            "file": {
                "filename": old["spec"]["filename"],
                "size": len(good),
                "sha256": sha256(good).hexdigest(),
            },
        },
    )
    assert row["revision"] == 2 and row["upload_id"] != str(sid)
    call(s, "uploads/" + row["upload_id"] + "/content", "PUT", data=good)
    stale = {
        "event_id": event["event_id"],
        "schema_version": 1,
        "session_id": str(sid),
        "batch_id": b["id"],
        "item_revision": 1,
        "dispatch_generation": event["generation"],
    }
    mq([{"id": event["event_id"], "queue": "contract.import.batch", "body": stale}])
    batch_submit(s, current(s, path))
    from async_client import accepted
    from probe import wait

    receipt = accepted(s, "uploads/" + row["upload_id"])
    wait(s, receipt["contract_id"], receipt["version_id"])
    assert (
        sql(f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'")
        == "1"
    )
    assert call(s, f"uploads/{sid}")["state"] == "rejected"
    save(
        "stale-revision", {"old": str(sid), "new": row["upload_id"], "receipt": receipt}
    )


if __name__ == "__main__":
    session = token("writer")
    redelivery(session)
    crash(session, True)
    crash(session, False)
    corrected(session)
    print(
        "two actual unacked redeliveries, crash, stale executor and stale revision verified"
    )
