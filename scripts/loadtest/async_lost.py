"""Discard upstream responses and replay while both subscriptions are paused."""

import json
import os
import subprocess

from async_drill import Op, gate, once
from lab import LAB, run
from probe import call, save, token


def lose(s, uid, payload, batch=""):
    job = {
        "ID": uid,
        "Batch": batch,
        "Authorization": s.headers["Authorization"],
        "Body": payload,
    }
    subprocess.run(
        [
            str(LAB / "upload-test.exe"),
            "-test.run",
            "^TestLostHTTPResponse$",
            "-test.v",
        ],
        input=json.dumps(job),
        text=True,
        env={**os.environ, "DOCPILOT_ISOLATED_DISPATCH": "1"},
        check=True,
        timeout=75,
    )


def main():
    s = token("writer")
    ops = [Op(s, kind) for kind in ("single", "batch")]
    checks = []
    gate(single_consume=False, batch_consume=False)
    try:
        for op in ops:
            lose(s, op.sid, op.payload, op.batch["id"] if op.batch else "")
            state = op.db()
            assert (
                state["state"] == "queued"
                and state["generation"] == 1
                and state["execution"] == 0
            )
            assert "receipt" not in call(s, op.up)
            checks.append({"queued": state})
    finally:
        gate(single_consume=True, batch_consume=True)
    for op, record in zip(ops, checks, strict=True):
        record["after"] = op.done()
        assert record["after"]["generation"] == record["after"]["execution"] == 1
        op.action()
        record["effects"] = once(op)
    # Replaying after stage cleanup must use the original permanent receipt.
    run(["run", "--rm", "--no-deps", "-T", "cleanup"])
    for _ in range(5):
        run(["run", "--rm", "--no-deps", "-T", "cleanup", "--apply"])
        if all(op.db()["cleaned"] for op in ops):
            break
    for op, record in zip(ops, checks, strict=True):
        assert op.db()["cleaned"]
        op.action()
        current = op.done()
        assert current["execution"] == current["generation"] == 1
        assert record["after"]["formal_version"] == current["formal_version"]
        assert once(op) == record["effects"]
        record["post_cleanup"] = current
    save("lost-dispatch", checks)
    print(
        "dropped single and batch 202, same-key retry before and after acceptance, one generation"
    )


if __name__ == "__main__":
    main()
