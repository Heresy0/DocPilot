"""Token expiry and dependency loss on the isolated authorization chain."""

import time

from async_drill import Op, expect, gate, once
from auth_outage import short_lived, verify_jwks_recovery
from lab import KC, PROJECT, sql
from permissions import redact
from probe import call, save, token


def short_valid(op):
    user = short_lived()
    for _ in range(15):
        if call(user, op.up, status=(200, 401)) != 401:
            return user
        time.sleep(0.15)
    raise RuntimeError("no usable lifetime in the isolated realm")


def main():
    assert PROJECT == "dp-async-f6b8572" and KC == "http://127.0.0.1:31843"
    client = token("writer")
    op = Op(client, "single")
    try:
        sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_token() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN PERFORM pg_sleep(6); RETURN NEW; END $$;
                CREATE TRIGGER lab_token AFTER INSERT ON uploads.dispatches
                 FOR EACH ROW WHEN (NEW.session_id='{op.sid}') EXECUTE FUNCTION uploads.lab_token()""")
        short = short_valid(op)
        call(short, op.up + "/dispatch", "POST", (401,), json=op.payload)
    finally:
        sql("DROP TRIGGER IF EXISTS lab_token ON uploads.dispatches")
    assert (
        sql(
            f"SELECT NOT EXISTS(SELECT FROM uploads.dispatches WHERE session_id='{op.sid}')"
        )
        == "t"
    )
    assert call(client, op.up)["state"] == "staged"
    redact(short, op.up, status=(401,))
    verify_jwks_recovery(client)
    gate(single_consume=False)
    try:
        short = short_valid(op)
        call(short, op.up + "/dispatch", "POST", (202,), json=op.payload)
        time.sleep(6)
        redact(short, op.up, status=(401,))
        assert op.db()["state"] == "queued"
    finally:
        gate(single_consume=True)
    registered = op.done()
    other = Op(client, "batch")
    fn = "uploads.can_edit(uuid,uuid,uuid,boolean)"
    sql(f"REVOKE EXECUTE ON FUNCTION {fn} FROM upload_front")
    try:
        redact(client, other.up, status=(503,))
        other.action(status=(503,))
    finally:
        sql(f"GRANT EXECUTE ON FUNCTION {fn} TO upload_front")
    fn = "uploads.delegated_editor(uuid,uuid,uuid,text)"
    sql(f"REVOKE EXECUTE ON FUNCTION {fn} FROM upload_worker")
    try:
        other.action()
        events = (
            "uploads.import_events"
            if sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t"
            else "uploads.outbox"
        )
        expect(
            f"SELECT published_at IS NOT NULL FROM {events} WHERE session_id='{other.sid}'"
        )
        time.sleep(2)
        blocked = other.db()
        assert (
            blocked["state"] == "queued"
            and not blocked["receipt"]
            and not blocked["attempts"]
        )
    finally:
        sql(f"GRANT EXECUTE ON FUNCTION {fn} TO upload_worker")
    save(
        "identity-async",
        {
            "short_inflight": 401,
            "committed_after_expiry": registered,
            "worker_blocked": blocked,
            "restored": other.done(),
            "unique": [once(op), once(other)],
        },
    )
    print(
        "expired before dispatch blocked, queued delegation survives token expiry, JWKS and ACL recovered"
    )


if __name__ == "__main__":
    main()
