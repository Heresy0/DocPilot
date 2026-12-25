"""Batch preview, invalid rows and permission checks in a fresh library."""

from uuid import UUID, uuid4

from async_client import accepted, batch_submit
from batch import confirm, current, make, manifest
from lab import fresh_library, sql
from permissions import grant, redact
from probe import call, create, document, key, save, token, wait


def preflight(s, lib):
    data = document("bad manifest")
    prefix = uuid4().hex
    good = make(1, prefix, data)
    original = manifest(lib, [good])
    rejected = []

    def check(b, code=422):
        call(s, "imports", "POST", json=b, headers=key(), status=(code,))
        rejected.append(code)

    check(original | {"csv": original["csv"].replace("row_key,", "")})
    check(manifest(lib, [good, make(2, prefix, data) | {"row_key": "R001"}]))
    check(original | {"csv": original["csv"] + "X" * 262145}, 413)
    check(manifest(lib, [make(i, prefix, data) for i in range(101)]), 413)
    check(original | {"files": original["files"] * 2})
    check(
        original
        | {"files": original["files"] + [{"filename": "additional.pdf", "size": 10}]}
    )
    foreign = create(s, fresh_library())
    occupied = call(s, "contracts/" + foreign)["number"]
    rows = [
        good,
        make(2, prefix, data),
        make(3, prefix, data, foreign),
        make(4, prefix, data) | {"size": 20971521},
        make(5, prefix, data) | {"number": "DUP"},
        make(6, prefix, data) | {"number": "DUP"},
        make(7, prefix, data) | {"amount": "1.23"},
        make(8, prefix, data) | {"filename": "../other.pdf"},
        make(9, prefix, data) | {"number": occupied},
    ]
    body = manifest(lib, rows)
    body["files"].pop(1)
    h = key()
    preview = call(s, "imports", "POST", json=body, headers=h)
    errors = [r.get("issue") for r in preview["items"]]
    assert errors == [
        None,
        "missing_file",
        "invalid_target",
        "too_large",
        "duplicate_target",
        "duplicate_target",
        "invalid_fields",
        "invalid_file",
        "number_conflict",
    ], errors
    assert (
        sql(f"SELECT count(*) FROM contracts WHERE knowledge_base_id='{UUID(lib)}'")
        == "0"
    )
    call(s, "imports", "POST", json=original, headers=h, status=(409,))
    path = "imports/" + preview["id"]
    for invalid in (
        "imports?offset=-1",
        path + "?offset=bad",
        path + "/items?limit=101",
    ):
        call(s, invalid, status=(422,))
    brief = next(row for row in call(s, "imports") if row["id"] == preview["id"])
    assert set(brief) == {"id", "library_id", "digest", "created", "confirmed"}
    page = call(s, path + "/items?state=failed&limit=2")
    assert page["total"] == 9 and page["next"] == 2 and len(page["items"]) == 2
    call(s, path + "/confirm", "POST", json={"digest": "0" * 64}, status=(409,))
    batch = call(s, path + "/confirm", "POST", json={"digest": preview["digest"]})
    assert [bool(row.get("upload_id")) for row in batch["items"]] == [True] + [
        False
    ] * 8
    up = "uploads/" + batch["items"][0]["upload_id"]
    call(s, up + "/content", "PUT", data=data)
    batch_submit(s, batch, [batch["items"][0]])
    rec = accepted(s, up)
    wait(s, rec["contract_id"], rec["version_id"])
    assert current(s, path)["counts"] == {"ready": 1, "failed": 8}
    return path, rejected, errors


def rights(s, lib, path):
    uid = sql("SELECT id FROM users WHERE name='writer'")
    for name in ("peer", "outside", "none"):
        other = token(name)
        redact(other, path)
        redact(other, path + "/items")
        call(
            other,
            path + "/items/R001/retry",
            "POST",
            json={"revision": 1},
            status=(404,),
        )
        assert all(r["id"] != path.split("/")[1] for r in call(other, "imports"))
    try:
        grant(uid, lib, "viewer")
        redact(s, path)
        call(s, path + "/items/R001/retry", "POST", json={"revision": 1}, status=(404,))
    finally:
        grant(uid, lib, "admin")
    assert current(s, path)["counts"]["ready"] == 1


def prepare(s, lib, row, data):
    path, batch = confirm(s, manifest(lib, [row]), key())
    up = "uploads/" + batch["items"][0]["upload_id"]
    call(s, up + "/content", "PUT", data=data)
    return path, up


if __name__ == "__main__":
    s = token("writer")
    lib = fresh_library()
    path, invalid, issues = preflight(s, lib)
    rights(s, lib, path)
    save("batch-preflight", {"path": path, "invalid": invalid, "issues": issues})
    print("preflight, mixed success, owner and ACL passed")
