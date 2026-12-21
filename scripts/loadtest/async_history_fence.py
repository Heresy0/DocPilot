"""An existing contract awaiting review must not stall an unrelated group."""

from uuid import uuid4

from async_client import accepted, batch_submit, rejected
from async_drill import expect
from batch import confirm, make, manifest
from lab import fresh_library, sql
from probe import call, create, document, key, save, spec, token, wait
from single import review, stage, submit, verify


def main():
    s = token("writer")
    lib = fresh_library()
    awaiting, advanced = create(s, lib), create(s, lib)
    waiting = document("gate", "scan")
    first = submit(s, stage(s, spec(lib, awaiting, waiting), waiting))
    assert wait(s, awaiting, first["version_id"])["state"] == "awaiting_review"
    base = document("base")
    prev = submit(s, stage(s, spec(lib, advanced, base), base))
    assert wait(s, advanced, prev["version_id"])["state"] == "ready"
    data = [document("fence" + str(i)) for i in range(3)]
    payload = manifest(
        lib,
        [
            make(i + 1, uuid4().hex, data[i], cid)
            for i, cid in enumerate([awaiting, advanced, ""])
        ],
    )
    lines = payload["csv"].splitlines()
    payload["csv"] = (
        "\r\n".join(
            line + extra
            for line, extra in zip(
                lines, [",group_key,version_order", ",W,1", ",X,1", ",Z,1"], strict=True
            )
        )
        + "\r\n"
    )
    path, b = confirm(s, payload, key())
    urls = ["uploads/" + row["upload_id"] for row in b["items"]]
    for url, content in zip(urls, data, strict=True):
        call(s, url + "/content", "PUT", data=content)
    competing = document("external")
    winner = submit(s, stage(s, spec(lib, advanced, competing, no=1), competing))
    assert wait(s, advanced, winner["version_id"])["state"] == "ready"
    result = batch_submit(s, b)
    assert {it["registration"] for it in result["items"]} == {
        "queued",
        "blocked",
        "rejected",
    }
    other = accepted(s, urls[2])
    assert wait(s, other["contract_id"], other["version_id"])["state"] == "ready"
    rejected(s, urls[1], 409)
    assert call(s, urls[0])["registration"] == "blocked"
    expect(
        f"SELECT count(*)=0 FROM uploads.dispatches WHERE batch='{b['id']}' AND state IN ('blocked','stopped') AND event_id IS NOT NULL"
    )
    review(s, verify(s, first, waiting))
    assert wait(s, awaiting, first["version_id"])["state"] == "ready"
    resolved = accepted(s, urls[0])
    assert resolved["contract_id"] == awaiting and resolved["number"] == 2
    assert wait(s, awaiting, resolved["version_id"])["state"] == "ready"
    assert (
        sql(f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'")
        == "5"
    )
    detail = call(s, "contracts/" + advanced)
    assert (
        detail["current_version_id"] == winner["version_id"]
        and detail["latest_version_no"] == 2
    )
    save(
        "history-fence", {"decision": result, "batch": call(s, path), "winner": winner}
    )
    print(
        "pending predecessor blocked only its group, advanced target rejected, other group ready"
    )


if __name__ == "__main__":
    main()
