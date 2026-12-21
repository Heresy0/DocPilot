"""Real ACL and delegation races at the three database boundaries."""

from uuid import UUID

from async_drill import Op, gate, mq, once
from lab import run, sql
from permissions import grant
from probe import call, save, token


def withdrawn(op, actor, reason):
    if reason == "permission":
        grant(actor, op.lib, "viewer")
        call(op.s, op.up, status=(404,))
    elif reason == "expire":
        op.expire()
    else:
        op.action(reason)


def check(op, actor, moment, reason):
    if moment == "queued":
        gate(**{op.kind + "_consume": False})
    else:
        op.delay(True, moment, 5)
    try:
        op.action()
        if moment == "queued":
            assert op.db()["state"] == "queued"
            if reason == "expire":
                # A stage may reach its normal TTL during an outage. Protect
                # dispatch states from the real cleanup implementation.
                sql(
                    f"UPDATE uploads.sessions SET expires=now()-interval '1 second' WHERE id='{op.sid}'"
                )
                run(["run", "--rm", "--no-deps", "-T", "cleanup", "--apply"])
                assert not op.db()["cleaned"]
        else:
            op.sleeping()
        withdrawn(op, actor, reason)
    finally:
        if moment == "queued":
            gate(**{op.kind + "_consume": True})
        else:
            op.delay(False, moment)
    terminal = "paused" if reason == "pause" else "stopped"
    try:
        stopped = op.until(terminal)
        assert not stopped["receipt"] and not stopped["cleaned"]
        assert (
            sql(
                f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{UUID(op.lib)}'"
            )
            == "0"
        )
    finally:
        if reason == "permission":
            grant(actor, op.lib, "admin")
    result = {"moment": moment, "reason": reason, "initial": stopped}
    old = op.envelope()
    if reason == "cancel":
        op.action(status=(409,))
        mq([old])
        assert call(op.s, op.up)["state"] == "cancelled"
        return result
    if reason == "pause":
        op.action("resume")
    else:
        # Restoring a role is insufficient. The old proof alone is fenced.
        op.action(status=(409,))
        previous = op.grant
        assert op.authorize() != previous
        op.action()
    mq([old])
    result["recovered"] = op.done()
    assert result["recovered"]["generation"] == stopped["generation"] + 1
    once(op)
    return result


def paused_revoke(s):
    op = Op(s, "batch")
    gate(batch_consume=False)
    try:
        op.action()
        before = op.envelope()
        op.action("pause")
        row = call(s, op.path)["items"][0]
        assert row["registration"] == "paused" and row["delegation_id"] == op.grant
        op.action("revoke")
        op.action("revoke")
        op.action("resume")
        after = call(s, op.path)["items"][0]
        assert "delegation_id" not in after and after["registration"] == "stopped"
    finally:
        gate(batch_consume=True)
    mq([before])
    op.action(status=(409,))
    old = op.grant
    assert op.authorize() != old
    op.action()
    result = op.done()
    assert result["generation"] == 2 and result["execution"] == 1
    assert "delegation_id" not in call(s, op.path)["items"][0]
    save("authority-batch-paused-revoke", {"result": result, "effects": once(op)})
    print("paused row revoked, resume and stale delivery fenced", flush=True)


def main():
    actor = sql("SELECT id FROM users WHERE name='writer'")
    s = token("writer")
    paused_revoke(s)
    for kind in ("single", "batch"):
        for moment, reasons in [
            ("queued", ["permission", "revoke", "expire", "cancel"]),
            ("claimed", ["permission"]),
            ("verified", ["revoke", "cancel"] + (["pause"] if kind == "batch" else [])),
            ("commit", ["expire"]),
        ]:
            for reason in reasons:
                op = Op(s, kind)
                result = check(op, actor, moment, reason)
                save("authority-" + kind + "-" + moment + "-" + reason, result)
                print(kind, moment, reason, "fenced", flush=True)


if __name__ == "__main__":
    main()
