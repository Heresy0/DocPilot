"""Synthetic storage faults only in a fresh library of the private lab."""

from async_client import accepted
from async_drill import Op, control, expect, gate, once
from async_transactions import IMPORT, fail
from lab import PROJECT
from measure import counts
from originals import local, mutate
from probe import call, save, token
from single import verify


def readback(client):
    op = Op(client, "single")
    mutate(op.up, "newer")
    op.action()
    after = op.done()
    receipt = accepted(client, op.up)
    root = verify(client, receipt, op.data)
    local(receipt, "corrupt")
    call(client, root + "/file", status=(503,))
    local(receipt, "assert")
    local(receipt, "missing")
    verify(client, receipt, op.data)
    local(receipt, "compare")
    save("pinned-and-restored", {"result": after, "effects": once(op)})


def missing(client):
    op = Op(client, "single")
    mutate(op.up, "missing")
    op.action()
    state = op.until("stopped")
    assert state["session"] == "waiting" and state["reason"] == "stage_missing"
    assert not state["receipt"] and counts(op.lib)["versions"] == 0
    call(client, op.up + "/content", "PUT", data=op.data)
    op.action(status=(403, 409))
    old = op.grant
    assert op.authorize() != old
    op.action()
    save("missing-upload", {"before": state, "result": op.done(), "effects": once(op)})


def disrupted(client, poison):
    op = Op(client, "batch" if poison else "single")
    gate(single_consume=False, batch_consume=False)
    stopped = False
    try:
        op.action()
        expect(
            f"""SELECT o.published_at IS NOT NULL FROM uploads.dispatches d JOIN {IMPORT} o ON o.event_id=d.event_id WHERE d.session_id='{op.sid}'"""
        )
        if poison:
            fail([op], True)
        else:
            control("contract-originals", "stop")
            stopped = True
        gate(
            single_publish=False,
            batch_publish=False,
            single_consume=True,
            batch_consume=True,
        )
        first = op.until("retry", 90)
        assert not first["receipt"] and counts(op.lib)["versions"] == 0
        if poison:
            assert first["candidate"]
            mutate(op.up, "formal")
    finally:
        if stopped:
            control("contract-originals", "start")
        if poison:
            fail([op], False)
        gate(
            single_publish=True,
            batch_publish=True,
            single_consume=True,
            batch_consume=True,
        )
    if poison:
        state = op.until("stopped")
        assert state["session"] == "quarantined" and state["reason"] == "integrity"
        assert not state["receipt"] and counts(op.lib)["versions"] == 0
        assert call(client, op.up)["registration"] == "quarantined"
        op.action(status=(409,))
        save("candidate-mismatch", {"before": first, "after": state})
    else:
        save("minio-outage", {"before": first, "after": op.done(), "effects": once(op)})


if __name__ == "__main__":
    assert PROJECT == "dp-async-f6b8572"
    s = token("writer")
    readback(s)
    missing(s)
    disrupted(s, False)
    disrupted(s, True)
    print(
        "pinned reads, local damage, local repair, lost stage, storage outage, mismatched formal candidate passed"
    )
