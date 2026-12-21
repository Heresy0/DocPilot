"""Real Keycloak, live PostgreSQL grants, and synthetic files only."""

import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from async_client import dispatch
from async_client import grant as authorize
from lab import LAB, query, sql
from probe import WEB, call, create, document, key, save, spec, token, wait
from single import stage, submit


def accounts():
    realm = json.loads((LAB / "realm.json").read_text("utf8"))
    ids = {u["username"]: str(UUID(u["id"])) for u in realm["users"]}
    for name in ["reader", "none"]:
        sql(f"""INSERT INTO users(id,tenant_id,name,status,external_subject,created_at,updated_at)
           SELECT '{uuid4()}',id,'{name}','active','{ids[name]}',now(),now() FROM tenants
           WHERE name='Lab' AND NOT EXISTS(SELECT 1 FROM users WHERE external_subject='{ids[name]}')""")
    return {r["name"]: str(UUID(r["id"])) for r in query("SELECT name,id FROM users")}


def grant(uid, lib, level):
    assert level in ("viewer", "editor", "admin")
    sql(f"""INSERT INTO knowledge_base_user_grants(tenant_id,user_id,knowledge_base_id,permission,created_at,updated_at)
        SELECT tenant_id,id,'{UUID(lib)}','{level}',now(),now() FROM users WHERE id='{UUID(uid)}'
        ON CONFLICT(tenant_id,knowledge_base_id,user_id) DO UPDATE SET permission='{level}'""")


def wait_sql(q):
    # The deliberately delayed transaction sleeps seven seconds. Use a
    # wall-clock deadline independent of the local Compose round-trip time.
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if sql(q) == "t":
            return
        time.sleep(0.1)
    raise RuntimeError("lab condition not observed")


def redact(s, url, method="GET", status=(403, 404)):
    r = s.request(method, WEB + "/api/" + url, timeout=15)
    assert r.status_code in status, (url, r.status_code)
    assert set(r.json()) == {"code", "detail", "request_id", "retryable"}
    return r.status_code


def duplicate_subject(reader, uid, path, cid):
    # The contract DB only enforces uniqueness within one tenant. A duplicate
    # sub in a second tenant must not select an arbitrary actor.
    shadow = uuid4()
    try:
        sql(f"""INSERT INTO users(id,tenant_id,name,status,external_subject,created_at,updated_at)
           SELECT '{shadow}',t.id,'ambiguous-{shadow}','active',u.external_subject,now(),now()
           FROM tenants t CROSS JOIN users u WHERE t.name='Other' AND u.id='{UUID(uid)}'""")
        redact(reader, path, status=(403,))
        redact(reader, path + "/dispatch", "POST", status=(403,))
        call(reader, "contracts/" + cid, status=(403,))
    finally:
        sql(
            f"UPDATE users SET status='disabled',external_subject='{uuid4()}' WHERE id='{shadow}'"
        )
    assert call(reader, path)["state"] == "waiting"


def pause_acceptance(session):
    sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_hold_commit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
         BEGIN PERFORM pg_sleep(6); RETURN NEW; END $$;
         CREATE OR REPLACE TRIGGER lab_hold_commit AFTER UPDATE OF state ON uploads.sessions
         FOR EACH ROW WHEN (NEW.state='accepted' AND NEW.id='{UUID(session)}')
         EXECUTE FUNCTION uploads.lab_hold_commit()""")


def resume_acceptance():
    sql("DROP TRIGGER IF EXISTS lab_hold_commit ON uploads.sessions")


def competing_revocation(writer, reader, uid, lib):
    # The version transaction acquired the grant first. A competing downgrade
    # must wait for it. The accepted operation becomes invisible afterwards.
    data = document("grant-lock")
    cid = create(writer, lib)
    path = stage(reader, spec(lib, cid, data), data)
    session = path.split("/")[1]
    pause_acceptance(session)
    try:
        with ThreadPoolExecutor(2) as pool:
            authorization = authorize(reader, path, call(reader, path)["sha256"])
            request = pool.submit(dispatch, reader, path, authorization)
            wait_sql(
                "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE usename='upload_worker' AND wait_event='PgSleep')"
            )
            downgrade = pool.submit(grant, uid, lib, "viewer")
            wait_sql("""SELECT EXISTS(SELECT 1 FROM pg_stat_activity waiting
                       JOIN pg_stat_activity holder ON holder.pid=ANY(pg_blocking_pids(waiting.pid))
                       WHERE waiting.wait_event_type='Lock'
                       AND waiting.query LIKE '%INSERT INTO knowledge_base_user_grants%'
                       AND holder.usename='upload_worker' AND holder.wait_event='PgSleep')""")
            downgrade.result()
            response = request.result()
            assert response["registration"] == "queued"
    finally:
        resume_acceptance()
    redact(reader, path)
    assert (
        sql(
            f"SELECT count(*) FROM uploads.sessions WHERE id='{UUID(session)}' AND state='accepted'"
        )
        == "1"
    )
    grant(uid, lib, "editor")
    rec = submit(reader, path)
    assert wait(reader, cid, rec["version_id"])["state"] == "ready"
    assert len(call(writer, "contracts/" + cid)["versions"]) == 1
    return 202


def check():
    users = accounts()
    with ThreadPoolExecutor(5) as pool:
        writer, peer, reader, none, outside = list(
            pool.map(token, ["writer", "peer", "reader", "none", "outside"])
        )
    target = sql("""SELECT k.id FROM knowledge_bases k JOIN tenants t ON k.tenant_id=t.id
                    WHERE t.name='Lab' AND k.visibility='company' AND k.status='active'""")
    lib = str(UUID(target))
    assert lib in {item["id"] for item in call(writer, "contract-libraries")}
    cid = create(writer, lib)
    uid = users["reader"]
    data = document("during-auth")
    obj = spec(lib, cid, data)
    grant(uid, lib, "viewer")
    for client in (reader, none, outside):
        call(client, "uploads", "POST", json=obj, headers=key(), status=(404,))
        call(
            client,
            "contracts/" + cid + "/versions",
            "POST",
            files={"file": ("sample.pdf", data)},
            status=(404,),
        )
    grant(uid, lib, "editor")
    first = call(reader, "uploads", "POST", json=obj, headers=key())
    path = "uploads/" + first["id"]
    for other in (writer, peer, none, outside):
        redact(other, path)
        redact(other, path + "/dispatch", "POST")
    try:
        duplicate_subject(reader, uid, path, cid)
        with socket.create_connection(("127.0.0.1", 31842), timeout=30) as sock:
            sock.sendall(
                (
                    f"PUT /api/{path}/content HTTP/1.1\r\nHost: 127.0.0.1:31842\r\nAuthorization: "
                    + reader.headers["Authorization"]
                    + f"\r\nContent-Length: {len(data)}\r\n\r\n"
                ).encode()
                + data[:36]
            )
            wait_sql(
                f"SELECT state='receiving' FROM uploads.sessions WHERE id='{UUID(first['id'])}'"
            )
            grant(uid, lib, "viewer")
            sock.sendall(data[36:])
            assert b" 404 " in sock.recv(200)
        redact(reader, path)
        grant(uid, lib, "editor")
        assert call(reader, path)["state"] == "waiting"
        call(reader, path + "/content", "PUT", data=data)
        grant(uid, lib, "viewer")
        redact(reader, path + "/dispatch", "POST")
        grant(uid, lib, "editor")
        # The second check must be in the business transaction. Widen the
        # gap immediately after the remote PUT using only a lab DB trigger.
        sql("""CREATE OR REPLACE FUNCTION uploads.lab_wait() RETURNS TRIGGER LANGUAGE plpgsql AS $$
             BEGIN PERFORM pg_sleep(7); RETURN NEW; END $$;
             CREATE OR REPLACE TRIGGER lab_wait BEFORE UPDATE OF verified ON uploads.candidates
             FOR EACH ROW WHEN (NEW.verified IS NOT NULL) EXECUTE FUNCTION uploads.lab_wait();""")
        try:
            authorization = authorize(reader, path, obj["sha256"])
            dispatch(reader, path, authorization)
            wait_sql(
                "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE usename='upload_worker' AND wait_event='PgSleep')"
            )
            grant(uid, lib, "viewer")
            wait_sql(
                f"SELECT state='stopped' FROM uploads.sessions WHERE id='{UUID(first['id'])}'"
            )
            redact(reader, path)
        finally:
            sql("DROP TRIGGER IF EXISTS lab_wait ON uploads.candidates")
        assert not call(writer, "contracts/" + cid)["versions"]
        grant(uid, lib, "admin")
        dispatch(reader, path, authorize(reader, path, obj["sha256"]))
        record = submit(reader, path)
        wait(reader, cid, record["version_id"])
        grant(uid, lib, "viewer")
        redact(reader, path)
        redact(reader, path + "/dispatch", "POST")
        grant(uid, lib, "editor")
        assert submit(reader, path)["version_id"] == record["version_id"]
        raced = competing_revocation(writer, reader, uid, lib)
        for table, pk in [
            ("users", uid),
            ("tenants", sql("SELECT id FROM tenants WHERE name='Lab'")),
            ("knowledge_bases", lib),
        ]:
            try:
                sql(f"UPDATE {table} SET status='disabled' WHERE id='{UUID(pk)}'")
                redact(reader, path)
            finally:
                sql(f"UPDATE {table} SET status='active' WHERE id='{UUID(pk)}'")
    finally:
        grant(uid, lib, "viewer")
    # Establish an editor inherited from the department with a lower direct grant.
    dept = query("""SELECT d.id,g.knowledge_base_id FROM departments d JOIN tenants t ON t.id=d.tenant_id
                 JOIN knowledge_base_department_grants g ON g.department_id=d.id WHERE t.name='Lab'""")[
        0
    ]
    did, restricted = map(str, (UUID(dept["id"]), UUID(dept["knowledge_base_id"])))
    grant(users["peer"], restricted, "viewer")
    try:
        sql(
            f"UPDATE knowledge_base_department_grants SET permission='editor' WHERE department_id='{did}' AND knowledge_base_id='{restricted}'"
        )
        dcid = create(writer, restricted)
        dep_obj = spec(restricted, dcid, data)
        dep = stage(peer, dep_obj, data)
        sql(f"UPDATE departments SET status='disabled' WHERE id='{did}'")
        redact(peer, dep)
        redact(peer, dep + "/dispatch", "POST")
        call(
            peer,
            "contracts/" + dcid + "/versions",
            "POST",
            files={"file": ("sample.pdf", data)},
            status=(404,),
        )
        sql(f"UPDATE departments SET status='active' WHERE id='{did}'")
        # Keep the second library empty of versions for the independent demo.
        assert call(peer, dep)["state"] == "staged"
    finally:
        sql(
            f"UPDATE departments SET status='active' WHERE id='{did}';UPDATE knowledge_base_department_grants SET permission='viewer' WHERE department_id='{did}' AND knowledge_base_id='{restricted}'"
        )
        grant(users["peer"], restricted, "admin")
    save(
        "permissions",
        {
            "verified": [
                "tenant",
                "user",
                "kb",
                "editor",
                "admin",
                "viewer",
                "company",
                "other_tenant",
                "different_owner",
                "department",
                "mid_upload",
                "post_stage",
                "post_archive",
                "ambiguous_sub",
                "grant_lock",
                "redaction",
                "restore",
            ],
            "grant_lock_response": raced,
            "recovered": record,
        },
    )
    print("revocations and recovery passed")


if __name__ == "__main__":
    check()
