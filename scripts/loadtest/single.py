"""Verify legacy and staged uploads with the same fixtures."""

import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from async_client import dispatch, grant, register, rejected
from probe import WEB, call, create, document, key, save, spec, token, wait


def stage(s, obj, data):
    u = call(s, "uploads", "POST", json=obj, headers=key())
    path = "uploads/" + u["id"]
    result = call(s, path + "/content", "PUT", data=data)
    assert result["sha256"] == sha256(data).hexdigest()
    return path


def submit(s, path):
    return register(s, path)


def verify(s, receipt, data):
    root = f"contracts/{receipt['contract_id']}/versions/{receipt['version_id']}"
    f = s.get(WEB + "/api/" + root + "/file", timeout=15)
    assert f.content == data
    t = call(s, "contract-tasks/" + receipt["task_id"])
    assert t["version_id"] == receipt["version_id"]
    return root


def review(s, root):
    pages = call(s, root + "/ocr-review")["pages"]
    assert pages
    call(
        s,
        root + "/ocr-review",
        "POST",
        json={"pages": [{"page": p["page"], "text": p["text"]} for p in pages]},
    )


def main():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    metrics = []
    for i in range(3):
        cid = create(s, lib)
        data = document(i)
        start = time.perf_counter()
        path = stage(s, spec(lib, cid, data), data)
        staged = time.perf_counter()
        receipt = submit(s, path)
        accepted = time.perf_counter()
        wait(s, cid, receipt["version_id"])
        metrics.append(
            {
                "bytes": len(data),
                "stage": staged - start,
                "accept": accepted - start,
                "total": time.perf_counter() - start,
            }
        )
    save("go-single", metrics)
    print(metrics)
    cid = create(s, lib)
    results = []
    for n, kind in enumerate(("pdf", "docx", "scan")):
        data = document(n, kind)
        name = "sample.docx" if kind == "docx" else "sample.pdf"
        path = stage(s, spec(lib, cid, data, name, n), data)
        if n == 0:
            authorization = grant(s, path, sha256(data).hexdigest())
            with ThreadPoolExecutor(2) as pool:
                replies = list(
                    pool.map(
                        lambda _, path=path, authorization=authorization: (
                            s.post(
                                WEB + "/api/" + path + "/dispatch",
                                json={"delegation_id": authorization},
                                timeout=30,
                            ).status_code
                        ),
                        range(2),
                    )
                )
            assert 202 in replies and set(replies) <= {200, 202, 409, 429}
        r = submit(s, path)
        assert r["number"] == n + 1 and not r["reused"]
        vid = r["version_id"]
        assert submit(s, path)["version_id"] == vid
        v = wait(s, cid, vid)
        root = verify(s, r, data)
        if kind == "scan":
            assert v["state"] == "awaiting_review"
            assert call(s, "contracts/" + cid)["current_version_no"] == 2
            review(s, root)
            wait(s, cid, vid)
        assert call(s, "contracts/" + cid)["current_version_id"] == vid
        results.append({"path": path, "receipt": r, "sha256": sha256(data).hexdigest()})
    data = document(0)
    obj = spec(lib, cid, data, no=3)
    r = submit(s, stage(s, obj, data))
    assert (
        r["reused"]
        and not r["current"]
        and r["version_id"] == results[0]["receipt"]["version_id"]
    )
    obj["target"]["fields"] = {"party_a": "冲突字段"}
    conflict = stage(s, obj, data)
    dispatch(s, conflict, grant(s, conflict, obj["sha256"]))
    rejected(s, conflict, 409)
    assert len(call(s, "contracts/" + cid)["versions"]) == 3
    assert (
        s.post(WEB + "/internal/v1/upload-targets/check", timeout=10).status_code == 404
    )
    save("stage2", results)
    print("PDF, DOCX, scan, OCR, prior reuse, conflict, parallel submit", replies)


if __name__ == "__main__":
    main()
