"""Admission/transaction-one checks. Run with both import publishers paused."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from async_client import accepted, bulk, dispatch, enqueue, grant
from batch import confirm, make, manifest
from lab import LAB, fresh_library, query, sql
from probe import call, create, document, key, save, spec, token, wait
from single import verify


def fail_next(target, sid):
    # Fail only the one lab operation. Keep all other events and triggers intact.
    ident = str(UUID(sid))
    assert target in ("uploads.outbox", "public.outbox_events")
    col = "session_id" if target == "uploads.outbox" else "subject_id"
    return f"""CREATE FUNCTION uploads.lab_abort_queue() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN IF NEW.{col}::text='{ident}' THEN RAISE SQLSTATE '58000'; END IF; RETURN NEW; END $$;
    CREATE TRIGGER lab_abort_queue BEFORE INSERT ON {target} FOR EACH ROW EXECUTE FUNCTION uploads.lab_abort_queue();"""


def inspect(s, lib, cid, single, batch):
    out = call(s, f"uploads?library_id={lib}&contract_id={cid}")
    assert single[8:] in out["upload_ids"], out
    for uri in (single, batch):
        state = call(s, uri)
        assert (
            state["registration"] == "queued"
            and state["document"] == "none"
            and not state.get("receipt")
        ), state
    assert (
        sql(f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'")
        == "0"
    )


def main(s):
    target = "public.outbox_events" if "--shared" in sys.argv else "uploads.outbox"
    lib = fresh_library()
    cid = create(s, lib)
    data = document(515)
    obj = spec(lib, cid, data)
    sid = call(s, "uploads", "POST", headers=key(), json=obj)["id"]
    path = "uploads/" + sid
    g = {"confirm": True, "sha256": obj["sha256"]}
    call(s, path + "/delegation", "POST", (409,), json=g)
    call(s, path + "/content", "PUT", data=data)
    call(s, path + "/submit", "POST", (409,))
    call(s, path + "/delegation", "POST", (409,), json=g | {"sha256": "0" * 64})
    call(s, path + "/delegation", "POST", (422,), json=g | {"confirm": False})
    for bad in (
        {},
        {"priority": 1},
        {"actor": sid},
        {"queue": "contract.import.single"},
        {"delegation_id": sid},
    ):
        call(s, path + "/dispatch", "POST", (422, 409), json=bad)
    auth = grant(s, path, obj["sha256"])
    assert grant(s, path, obj["sha256"]) == auth
    call(
        s,
        path + "/dispatch",
        "POST",
        (409,),
        headers=key(),
        json={"delegation_id": auth},
    )
    sql(fail_next(target, sid))
    try:
        call(s, path + "/dispatch", "POST", (503,), json={"delegation_id": auth})
        assert call(s, path)["state"] == "staged"
        assert (
            sql(f"SELECT count(*) FROM uploads.dispatches WHERE session_id='{sid}'")
            == "0"
        )
    finally:
        sql(
            f"DROP TRIGGER lab_abort_queue ON {target}; DROP FUNCTION uploads.lab_abort_queue()"
        )
    bp, b = confirm(s, manifest(lib, [make(1, uuid4().hex, data)]), key())
    row = b["items"][0]
    second = "uploads/" + row["upload_id"]
    call(s, second + "/content", "PUT", data=data)
    _, payload = bulk(s, b)
    op = payload["items"][0]
    call(
        s,
        second + "/dispatch",
        "POST",
        (409,),
        json={"delegation_id": op["delegation_id"]},
    )
    for n in (0, 2):
        call(
            s,
            bp + "/dispatch",
            "POST",
            (422, 409),
            json=payload | {"items": [op | {"revision": n}]},
        )
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [
            pool.submit(dispatch, s, path, auth)
            if i % 2
            else pool.submit(enqueue, s, bp, payload)
            for i in range(6)
        ]
        for j in jobs:
            result = j.result()
            assert (result["items"][0] if "items" in result else result)[
                "registration"
            ] == "queued"
    inspect(s, lib, cid, path, second)
    counts = query(f"""SELECT d.session_id,d.kind,d.generation,d.event_id,d.state,o.attempts
      FROM uploads.dispatches d JOIN {target} o USING(event_id) WHERE d.session_id IN ('{sid}','{row["upload_id"]}')""")
    assert len(counts) == 2 and {r["kind"] for r in counts} == {"single", "batch"}
    assert all(r["generation"] == 1 and r["attempts"] == 0 for r in counts)
    save(
        "dispatch-queued",
        {
            "lib": lib,
            "cid": cid,
            "path": path,
            "auth": auth,
            "bp": bp,
            "payload": payload,
            "second": second,
            "counts": counts,
        },
    )
    print(
        "transaction rollback, actor, digest, revision, source, replay, 202 without registration verified"
    )


def finished(s):
    case = json.loads(
        max(
            LAB.glob("dispatch-queued-*.json"), key=lambda p: p.stat().st_mtime
        ).read_text()
    )
    results = []
    for path in (case["path"], case["second"]):
        receipt = accepted(s, path)
        assert (
            wait(s, receipt["contract_id"], receipt["version_id"])["state"] == "ready"
        )
        verify(s, receipt, document(515))
        results.append(call(s, path))
    assert dispatch(s, case["path"], case["auth"])["registration"] == "accepted"
    assert (
        enqueue(s, case["bp"], case["payload"])["items"][0]["registration"]
        == "accepted"
    )
    assert (
        sql(
            f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{case['lib']}'"
        )
        == "2"
    )
    save("dispatch-completed", results)
    print("two ready receipts and downloads matched, late replay idempotent")


if __name__ == "__main__":
    (finished if "--finished" in sys.argv else main)(token("writer"))
