"""Operator recovery, mode interlock and independent ingress switches."""

import os
import subprocess
from uuid import UUID, uuid4

from atomic import tally
from batch import make, manifest
from batch_faults import prepare
from lab import ROOT, WEB, fresh_library, query, run, sql, wait_uploads
from probe import call, create, document, key, save, spec, token, wait
from single import stage, submit, verify


def flags(s, single, batch):
    os.environ.update(LAB_SINGLE=str(int(single)), LAB_BATCH=str(int(batch)))
    run(
        [
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--wait",
            "--wait-timeout",
            "60",
            "api",
            "uploads",
        ]
    )
    wait_uploads()
    cfg = s.get(WEB + "/ui/config", timeout=10).json()
    assert (cfg["upload_service"], cfg["batch_import"]) == (single, batch)
    assert cfg["upload_paused"] != single


def writer_flags(s, lib):
    data = document("pause")
    c = create(s, lib)
    target = spec(lib, c, data)
    op = stage(s, target, data)
    row = make(1, uuid4().hex, data)
    path, up = prepare(s, lib, row, data)
    try:
        flags(s, False, True)
        call(s, op + "/submit", "POST", status=(409,))
        call(s, "uploads", "POST", headers=key(), json=target, status=(409,))
        call(
            s,
            "contracts/" + c + "/versions",
            "POST",
            files={"file": ("test.pdf", data)},
            status=(409,),
        )
        assert call(s, op)["state"] == "staged"
        batch = submit(s, up)
        flags(s, True, False)
        call(
            s,
            "imports",
            "POST",
            json=manifest(lib, [row]),
            headers=key(),
            status=(409,),
        )
        call(s, path + "/confirm", "POST", json={}, status=(409,))
        call(s, up + "/submit", "POST", status=(409,))
        assert call(s, path)["registered"] == 1
        assert call(s, up)["receipt"]["task_id"] == batch["task_id"]
        one = submit(s, op)
    finally:
        flags(s, True, True)
    for record in (batch, one):
        assert wait(s, record["contract_id"], record["version_id"])["state"] == "ready"
        verify(s, record, data)
    print("independent API, shared session and UI switches passed", flush=True)
    return {"single": one, "batch": batch, "session": op.split("/")[1]}


def resolve(uid):
    run(
        [
            "exec",
            "-T",
            "postgres",
            "psql",
            "-X",
            "-q",
            "-v",
            "upload=" + str(UUID(uid)),
            "-U",
            "contracts",
            "-d",
            "contracts",
        ],
        stdin=(ROOT / "services/go/resolve.sql").read_text("utf8"),
        capture=True,
    )


def blocked(fn, *args):
    try:
        fn(*args)
    except subprocess.CalledProcessError as e:
        assert e.returncode != 0
    else:
        raise AssertionError("operation should have been blocked")


def drain(s, lib, accepted):
    data = document("drain")
    cid = create(s, lib)
    up = stage(s, spec(lib, cid, data), data)
    uid = str(UUID(up.split("/")[1]))
    sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_late_rollback() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'lab deferred failure'; END $$;
        CREATE CONSTRAINT TRIGGER lab_late_rollback AFTER UPDATE ON uploads.sessions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.state='accepted' AND NEW.id='{uid}')
        EXECUTE FUNCTION uploads.lab_late_rollback()""")
    try:
        call(s, up + "/submit", "POST", status=(503,))
    finally:
        sql("DROP TRIGGER IF EXISTS lab_late_rollback ON uploads.sessions")
    assert call(s, up)["registration"] == "unknown"
    assert set(tally(cid, uid).values()) == {0}
    blocked(resolve, uid)
    run(["mode", "paused"])
    blocked(run, ["mode", "legacy"])
    blocked(resolve, uid)
    assert sql("SELECT mode FROM uploads.writer") == "paused"
    resolve(accepted["session"])
    assert (
        call(s, "uploads/" + accepted["session"])["receipt"]["version_id"]
        == accepted["single"]["version_id"]
    )
    sql(
        f"UPDATE uploads.sessions SET changed=now()-interval '3 minutes' WHERE id='{uid}' AND state='unknown'"
    )
    resolve(uid)
    assert call(s, up)["state"] == "staged"
    blocked(resolve, uid)
    run(["mode", "legacy"])
    call(s, up + "/submit", "POST", status=(409,))
    run(["mode", "paused"])
    run(["mode", "go"])
    result = submit(s, up)
    wait(s, cid, result["version_id"])
    verify(s, result, data)
    assert set(tally(cid, uid).values()) == {1}
    print(
        "unknown prevents cutover, paused resolution and same-key recovery passed",
        flush=True,
    )
    return result


def capabilities():
    rows = query("""SELECT current_database() AS db,rolname,rolsuper,
      has_column_privilege(rolname,'public.contracts','latest_version_no','UPDATE') AS allocate,
      has_column_privilege(rolname,'public.contracts','current_version_id','UPDATE') AS publish,
      has_table_privilege(rolname,'public.upload_receipts','SELECT') AS old,
      has_any_column_privilege(rolname,'public.contract_outbox','UPDATE') AS relay,
      has_any_column_privilege(rolname,'public.users','UPDATE') AS bind_user,
      has_any_column_privilege(rolname,'public.knowledge_base_user_grants','UPDATE') AS change_acl,
      has_table_privilege(rolname,'public.contract_versions','DELETE') AS remove,
      has_schema_privilege(rolname,'uploads','CREATE') AS ddl
      FROM pg_roles WHERE rolname IN ('upload_app','upload_cleanup','upload_audit')""")
    assert len(rows) == 3
    for r in rows:
        assert r["db"] == "contracts" and r["allocate"] == (
            r["rolname"] == "upload_app"
        )
        assert not any(
            v for k, v in r.items() if k not in ("db", "rolname", "allocate")
        )
    return rows


if __name__ == "__main__":
    s = token("writer")
    lib = fresh_library()
    roles = capabilities()
    trace = writer_flags(s, lib)
    result = drain(s, lib, trace)
    save("switches", {"roles": roles, "flags": trace, "unknown": result})
