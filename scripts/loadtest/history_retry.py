"""One failed middle revision must not advance the published or latest pointer."""

import csv
from hashlib import sha256
from io import StringIO
from uuid import uuid4

from async_client import accepted, batch_submit, delegation_request
from batch import HEADER, confirm, current, make
from history import proof
from lab import fresh_library
from probe import call, document, key, save, token, wait
from resumable import put


def case():
    data = [document(f"repair-{i}") for i in (1, 2, 3)]
    raw = StringIO()
    header = HEADER + ["group_key", "version_order"]
    writer = csv.writer(raw)
    writer.writerow(header)
    files = []
    prefix = uuid4().hex
    for i, buf in enumerate(data, 1):
        # The manifest binds the original bad file. Repairing it requires a revision.
        row = make(
            i, prefix, buf if i != 2 else bytes(len(buf)), "" if i == 1 else "dynamic"
        )
        if i != 1:
            row.update(contract_id="", expected_version_no=i - 1)
        row.update(group_key="repair", version_order=i)
        writer.writerow([row.get(k, "") for k in header])
        files.append({k: row[k] for k in ("filename", "size", "sha256")})
    return {"library_id": fresh_library(), "csv": raw.getvalue(), "files": files}, data


def check():
    s = token("writer")
    manifest, data = case()
    h = key()
    path, b = confirm(s, manifest, h)
    a, failed, last = ["uploads/" + it["upload_id"] for it in b["items"]]
    call(s, a + "/content", "PUT", data=data[0])
    call(s, last + "/content", "PUT", data=data[2])
    batch_submit(s, b, [b["items"][0]])
    first = accepted(s, a)
    cid = first["contract_id"]
    wait(s, cid, first["version_id"])
    put(s, failed, bytes(len(data[1])), 1, 422)
    assert current(s, path)["counts"] == {"ready": 1, "failed": 1, "blocked": 1}
    assert call(s, "contracts/" + cid)["latest_version_no"] == 1
    url = path + "/items/R002/retry"
    fix = {
        "revision": 1,
        "file": manifest["files"][1] | {"sha256": sha256(data[1]).hexdigest()},
    }
    repaired = call(s, url, "POST", json=fix)
    assert repaired["revision"] == 2
    call(s, url, "POST", json=fix, status=(409,))
    # A stale revision must fail on the batch endpoint even with the right digest.
    call(
        s,
        path + "/delegations",
        "POST",
        status=(409,),
        json=delegation_request(s, b, [b["items"][1]]),
    )
    up = "uploads/" + repaired["upload_id"]
    assert up != failed
    call(s, up + "/content", "PUT", data=data[1])
    revised = current(s, path)
    queued = batch_submit(s, revised, revised["items"][1:])
    assert {i["registration"] for i in queued["items"]} == {"queued", "blocked"}
    for u, n in [(up, 2), (last, 3)]:
        receipt = accepted(s, u)
        assert receipt["contract_id"] == cid and receipt["number"] == n
        wait(s, cid, receipt["version_id"])
    assert confirm(s, manifest, h)[1]["counts"] == {"ready": 3}
    results = [
        proof(s, accepted(s, u), d) for u, d in zip([a, up, last], data, strict=True)
    ]
    detail = call(s, "contracts/" + cid)
    assert (
        len(detail["versions"])
        == detail["current_version_no"]
        == detail["latest_version_no"]
        == 3
    )
    save("history-retry", {"path": path, "versions": results})
    print("V2 corrected, stale revision denied, V1 to V3 verified")


if __name__ == "__main__":
    check()
