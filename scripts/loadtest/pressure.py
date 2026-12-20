"""Small private scratch mount and same-version races. Never fill a host volume."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from lab import LAB, run, sql, wait_uploads
from probe import WEB, call, create, document, key, save, spec, token, wait
from recovery import inventory
from serial import reload_api, sample
from single import stage, submit, verify


def disk(s, lib):
    cid = create(s, lib)
    data = sample(901, True)
    path = stage(s, spec(lib, cid, data), data)
    # A temporary Compose override gives just this process a 512 KiB tmpfs.
    # Only the pre-created large synthetic operation is submitted in this window.
    override = LAB / "small-volume.yml"
    override.write_text("""services:
  uploads:
    environment:
      CONTRACT_STORAGE_ROOT: /tiny
    tmpfs:
      - /tiny:size=512k,uid=999,gid=999,mode=0700
""")
    try:
        run(
            [
                "-f",
                str(override),
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--force-recreate",
                "uploads",
            ]
        )
        wait_uploads()
        call(s, path + "/submit", "POST", status=(503,))
        state = call(s, path)
        assert state["state"] == "staged" and not state.get("receipt")
        assert (
            sql(
                f"SELECT NOT EXISTS(SELECT 1 FROM uploads.candidates WHERE session_id='{UUID(state['id'])}')"
            )
            == "t"
        )
        assert not call(s, "contracts/" + cid)["versions"]
        assert not run(
            ["exec", "-T", "uploads", "ls", "-A", "/tiny"], capture=True
        ).strip()
    finally:
        reload_api(commits=2)
    result = submit(s, path)
    wait(s, cid, result["version_id"])
    verify(s, result, data)
    return result


def race(s, lib):
    cid = create(s, lib)
    files = [document("race-" + str(i)) for i in range(2)]
    headers = key()
    with ThreadPoolExecutor(4) as pool:
        rows = list(
            pool.map(
                lambda _: call(
                    s, "uploads", "POST", headers=headers, json=spec(lib, cid, files[0])
                ),
                range(4),
            )
        )
    assert len({r["id"] for r in rows}) == 1
    first = "uploads/" + rows[0]["id"]
    call(s, first + "/content", "PUT", data=files[0])
    call(
        s,
        "uploads",
        "POST",
        headers=headers,
        json=spec(lib, cid, files[1]),
        status=(409,),
    )
    second = stage(s, spec(lib, cid, files[1]), files[1])
    paths = [first, second]
    with ThreadPoolExecutor(2) as pool:
        statuses = list(
            pool.map(
                lambda path: (
                    s.post(WEB + "/api/" + path + "/submit", timeout=30).status_code
                ),
                paths,
            )
        )
    assert sorted(statuses) == [202, 409], statuses
    accepted = statuses.index(202)
    record = submit(s, paths[accepted])
    assert call(s, paths[1 - accepted])["registration"] == "rejected"
    wait(s, cid, record["version_id"])
    assert len(call(s, "contracts/" + cid)["versions"]) == 1
    verify(s, record, files[accepted])
    return {
        "status": statuses,
        "record": record,
        "loser": paths[1 - accepted].split("/")[1],
        "inventory": inventory(),
    }


if __name__ == "__main__":
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    result = disk(s, lib)
    print("ENOSPC and recovery", flush=True)
    try:
        races = [race(s, lib) for _ in range(3)]
        save("pressure", {"recovered": result, "races": races})
    finally:
        reload_api()
