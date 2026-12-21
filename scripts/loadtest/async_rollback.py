"""Fence a queued generation and hand off to the real fourth-stage binary."""

from uuid import uuid4

from async_drill import Op, control, gate, mq, once
from handover import mode, roles, sync
from lab import fresh_library, sql
from probe import call, create, document, key, save, spec, token, wait
from single import verify


def check():
    s = token("writer")
    registered = Op(s, "single")
    registered.action()
    registered.done()
    gate(batch_consume=False)
    try:
        pending = Op(s, "batch")
        pending.action()
        old = pending.envelope()
        gate(single_admit=False, batch_admit=False)
        assert pending.db()["state"] == "queued"
        pending.action("cancel")
        assert pending.db()["session"] == "cancelled"
        control("uploads-sync", "start")
        try:
            mode("go")
            roles("upload_app")
            mq([old, registered.envelope()])
            data = document("rollback")
            lib = fresh_library()
            cid = create(s, lib)
            payload = spec(lib, cid, data)
            call(s, "uploads", "POST", headers=key(), json=payload, status=(409,))
            path = sync(s, {"key": str(uuid4()), "spec": payload}, data)
            code, receipt = sync(s, path)
            assert code == 202
            assert wait(s, cid, receipt["version_id"])["state"] == "ready"
            verify(s, receipt, data)
            assert (
                call(s, registered.up)["receipt"]
                and call(s, pending.up)["state"] == "cancelled"
            )
            assert call(s, path)["receipt"]["version_id"] == receipt["version_id"]
            mode("async")
            assert sync(s, path)[0] == 409
            roles("upload_worker")
        finally:
            if sql("SELECT mode FROM uploads.writer") != "async":
                mode("async")
            control("uploads-sync", "stop")
    finally:
        gate(single_admit=True, batch_admit=True, batch_consume=True)
    after = Op(s, "batch")
    after.action()
    after.done()
    assert pending.db()["state"] == "stopped"
    assert (
        sql(
            f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{pending.lib}'"
        )
        == "0"
    )
    save(
        "sync-rollback",
        {
            "stopped": pending.db(),
            "before": once(registered),
            "sync": receipt,
            "after": once(after),
        },
    )
    print(
        "async -> drained and fenced -> sync -> async, old deliveries inert, both roles verified"
    )


if __name__ == "__main__":
    check()
