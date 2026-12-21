"""Independent publish/consume/admission switches and process outages."""

from async_drill import Op, control, depths, expect, gate, mq, once
from lab import sql
from probe import call, save, token


def early(s):
    # Knowing a genuine unpublished ID is insufficient to bypass Relay's
    # due time, operator pause or batch credits. The same real ID is
    # consumed again after Relay actually claims it.
    ops = [Op(s, kind) for kind in ("single", "batch")]
    gate(single_publish=False, batch_publish=False)
    try:
        for op in ops:
            op.action()
        messages = [op.envelope() for op in ops]
        mq(messages)
        for _ in range(10):
            stats = depths()
            if all(
                stats[m["queue"]]["ready"] == 0 and stats[m["queue"]]["consumers"] == 1
                for m in messages
            ):
                break
        else:
            raise AssertionError("both early deliveries were not consumed")
        assert all(
            op.db()["execution"] == 0 and op.db()["state"] == "queued" for op in ops
        )
    finally:
        gate(single_publish=True, batch_publish=True)
    results = [op.done() for op in ops]
    assert all(row["execution"] == 1 and row["generation"] == 1 for row in results)
    save("unreleased", [once(op) for op in ops])


def lanes(s, kind, other):
    ops = [Op(s, kind), Op(s, other)]
    blocked, live = ops
    gate(**{kind + "_admit": False, kind + "_consume": False, kind + "_publish": False})
    try:
        blocked.action(status=(409,))
        assert call(s, blocked.up)["state"] == "staged"
        assert (
            sql(
                f"SELECT count(*) FROM uploads.dispatches WHERE session_id='{blocked.sid}'"
            )
            == "0"
        )
        gate(**{kind + "_admit": True})
        for op in ops:
            op.action()
        live.done()
        event = blocked.envelope()
        q = event["queue"]
        before = depths()
        assert before[q]["ready"] == before[q]["consumers"] == 0
        assert blocked.db()["state"] == "queued"
        gate(**{kind + "_publish": True})
        other_op = Op(s, other)
        other_op.action()
        other_op.done()
        paused = depths()
        assert paused[q]["ready"] == 1 and paused[q]["consumers"] == 0
        assert not blocked.db()["receipt"]
        # Replay the exact envelope, a malformed one and one from the other queue.
        invalid = event | {"body": event["body"] | {"priority": 1}}
        mismatch = live.envelope() | {"queue": q}
        mq([event, invalid, mismatch])
        assert call(s, blocked.up)["document"] == "none"
    finally:
        gate(
            **{kind + "_admit": True, kind + "_consume": True, kind + "_publish": True}
        )
    completed = blocked.done()
    assert completed["execution"] == 1 and completed["generation"] == 1
    final = depths()
    assert final[q + ".dead"]["ready"] - before[q + ".dead"]["ready"] == 2, final
    return {"result": once(blocked), "before": before, "paused": paused, "final": final}


def outage(s, service):
    sql("UPDATE uploads.flow SET document_owner='paused'")
    pending = Op(s, "single")
    pending.action()
    receipt = pending.until("accepted")
    task = f"(SELECT (receipt->>'task_id')::uuid FROM uploads.sessions WHERE id='{pending.sid}')"
    events = "public.contract_outbox"
    if sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t":
        events = "uploads.document_events"
    due = f"SELECT published_at IS NULL FROM {events} WHERE task_id={task}"
    assert sql(due) == "t"
    first, second = Op(s, "single"), Op(s, "batch")
    control(service, "stop")
    try:
        sql("UPDATE uploads.flow SET document_owner='go'")
        for op in (first, second):
            op.action()
            call(s, op.up + "/submit", "POST", (409,))
        held = [op.db() for op in (first, second)]
        assert all(x["state"] == "queued" and not x["receipt"] for x in held)
        assert sql(due) == "t"
    finally:
        control(service, "start")
    for op in (first, second, pending):
        op.done()
    expect(f"SELECT published_at IS NOT NULL FROM {events} WHERE task_id={task}")
    results = [x.db() for x in (first, second)]
    assert [x["event_id"] for x in results] == [x["event_id"] for x in held]
    return {
        "pending": receipt,
        "held": held,
        "results": results,
        "unique": [once(x) for x in (first, second, pending)],
    }


def main():
    s = token("writer")
    early(s)
    for kind, other in (("batch", "single"), ("single", "batch")):
        save("isolated-" + kind, lanes(s, kind, other))
        print(
            kind,
            "switches, duplicate, malformed and other-queue messages passed",
            flush=True,
        )
    for service in ("upload-relay", "rabbitmq"):
        save("outage-" + service, outage(s, service))
        print(
            service,
            "stopped and restarted, both import categories and documents recovered",
            flush=True,
        )


if __name__ == "__main__":
    main()
