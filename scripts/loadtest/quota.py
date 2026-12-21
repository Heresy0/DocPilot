"""Exercise admission and concurrent corrections with metadata, not GiB of test files."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from batch import current, make, manifest
from lab import fresh_library, run, sql
from probe import WEB, call, key, save, token

MIB = 1 << 20
BAD = b"bad format"


def request(lib, sizes):
    prefix = uuid4().hex
    rows = [
        make(i, prefix, BAD) | {"size": size, "sha256": ""}
        for i, size in enumerate(sizes, 1)
    ]
    return {"json": manifest(lib, rows), "headers": key()}


def preview(s, req):
    return call(s, "imports?limit=100", "POST", **req)


def confirm(s, batch, status=(200,)):
    return call(
        s,
        "imports/" + batch["id"] + "/confirm?limit=100",
        "POST",
        json={"digest": batch["digest"]},
        status=status,
    )


def exercise(s, lib):
    large = [20 * MIB] * 51
    original = request(lib, large + [len(BAD), len(BAD)])
    other = request(lib, large + [4 * MIB])
    first = preview(s, original)
    second = preview(s, other)
    confirm(s, preview(s, request(lib, [10 * MIB])))
    path = "imports/" + first["id"]
    items = confirm(s, first)["items"][-2:]
    for it in items:
        call(
            s, "uploads/" + it["upload_id"] + "/content", "PUT", data=BAD, status=(422,)
        )

    # Both corrections fit separately. Only one fits the 1 GiB manifest.
    def correct(it):
        return s.post(
            WEB + "/api/" + path + "/items/" + it["row_key"] + "/retry",
            json={
                "revision": 1,
                "file": {"filename": it["spec"]["filename"], "size": 3 * MIB},
            },
            timeout=30,
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        status = list(pool.map(correct, items))
    assert sorted(status) == [200, 413], status
    revised = current(s, path)["items"][-2:]
    for old, row, code in zip(items, revised, status, strict=True):
        assert row["revision"] == (2 if code == 200 else 1)
        assert (row["upload_id"] == old["upload_id"]) == (code == 413)
    # The other preflight now exceeds the shared 2 GiB reservation limit.
    assert confirm(s, second, (429,)) == 429
    assert preview(s, other)["id"] == second["id"]
    assert not any(i.get("upload_id") for i in preview(s, other)["items"])
    call(s, "imports", "POST", status=(429,), **request(lib, large + [4 * MIB]))
    assert (
        sql(f"SELECT count(*) FROM contracts WHERE knowledge_base_id='{UUID(lib)}'")
        == "0"
    )
    save(
        "quota",
        {"correct": status, "preflight": 429, "confirm": 429, "unchanged": True},
    )
    print("reservation limit, replay, correction race and rollback passed")


if __name__ == "__main__":
    lib = fresh_library()
    try:
        exercise(token("writer"), lib)
    finally:
        # Only age the unsubmitted synthetic rows allocated by this run.
        sql(f"""UPDATE uploads.sessions SET expires=now()-interval '1 day'
                WHERE spec->'target'->>'library_id'='{UUID(lib)}' AND receipt IS NULL
                  AND state IN ('waiting','rejected')""")
        run(["run", "--rm", "-T", "--no-deps", "cleanup", "--apply"])
