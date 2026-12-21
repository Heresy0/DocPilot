"""Synthetic HTTP clients for the private upload lab only."""

import base64
import json
import socket
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from hashlib import sha256
from io import BytesIO

import requests
from docx import Document
from lab import KC, LAB, ROOT, WEB

sys.path.insert(0, str(ROOT))
from scripts.development.demo import pdf


def save(name, data):
    dest = LAB / f"{name}-{time.time_ns()}.json"
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    print(dest.name)


def token(name):
    user = next(
        u
        for u in json.loads((LAB / "realm.json").read_text())["users"]
        if u["username"] == name
    )
    s = requests.Session()
    s.trust_env = False
    res = s.post(
        KC + "/realms/contracts/protocol/openid-connect/token",
        data={
            "username": name,
            "password": user["credentials"][0]["value"],
            "client_id": "contract-workspace",
            "grant_type": "password",
        },
        timeout=10,
    )
    assert res.ok, res.status_code
    s.headers["Authorization"] = "Bearer " + res.json()["access_token"]
    # During Docker Desktop startup the Go and Java clocks sometimes lag each
    # other. Wait for both endpoints to see iat. Never change verifier leeway.
    issued = json.loads(
        base64.urlsafe_b64decode(res.json()["access_token"].split(".")[1] + "===")
    )["iat"]
    for path in ("/api/uploads/clock", "/ui/config"):
        for _ in range(80):
            stamp = s.get(WEB + path, timeout=10).headers["Date"]
            if parsedate_to_datetime(stamp).timestamp() >= issued + 4:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("isolated lab clocks out of sync")
    return s


def call(s, path, method="GET", status=(200, 201, 202), **kwargs):
    r = s.request(method, WEB + "/api/" + path, timeout=120, **kwargs)
    assert r.status_code in status, (
        path,
        r.status_code,
        r.text[:150] if r.status_code < 500 else "",
    )
    if r.status_code >= 400:
        return r.status_code
    return r.json()


def key(k=None):
    return {"Idempotency-Key": k or str(uuid.uuid4())}


def document(i, kind="pdf"):
    if kind == "scan":
        return (
            ROOT / "backend/tests/fixtures/pdfs/scanned_notice.pdf"
        ).read_bytes() + f"\n%{i}".encode()
    lines = [
        "示例公司合同 " + str(i),
        "甲方应在收到发票后30日内完成付款。",
        "逾期未付的，每日按欠款的千分之一支付违约金。",
    ]
    f = BytesIO()
    if kind == "docx":
        d = Document()
        for line in lines:
            d.add_paragraph(line)
        d.save(f)
    else:
        pdf(f, [lines], browser_preview=True)
    return f.getvalue()


def create(s, lib):
    return call(
        s,
        "contracts",
        "POST",
        json={
            "library_id": lib,
            "number": str(uuid.uuid4()),
            "title": "合成验收",
            "kind": "service",
        },
    )["id"]


def spec(lib, cid, data, name="sample.pdf", no=0):
    return {
        "target": {"library_id": lib, "contract_id": cid, "expected_version_no": no},
        "filename": name,
        "size": len(data),
        "sha256": sha256(data).hexdigest(),
    }


def wait(s, cid, vid):
    for _ in range(240):
        detail = call(s, "contracts/" + cid)
        v = next(v for v in detail["versions"] if v["id"] == vid)
        if v["state"] in ("ready", "awaiting_review", "failed"):
            assert v["state"] != "failed", v["task"]
            return v
        time.sleep(0.35)
    raise TimeoutError(cid)


def legacy(s, lib, data):
    cid = create(s, lib)
    t = time.perf_counter()
    v = call(
        s, f"contracts/{cid}/versions", "POST", files={"file": ("sample.pdf", data)}
    )
    accepted = time.perf_counter()
    wait(s, cid, v["id"])
    return {
        "bytes": len(data),
        "accept": accepted - t,
        "total": time.perf_counter() - t,
        "id": cid,
    }


def first(s, lib):
    cid = create(s, lib)
    data = document(1)
    obj = spec(lib, cid, data)

    def new(o, h=None, expect=200):
        return call(s, "uploads", "POST", json=o, headers=h or key(), status=(expect,))

    h = key()
    u = new(obj, h)
    assert new(obj, h) == u
    new(obj | {"filename": "other.pdf"}, h, 409)
    new(obj | {"size": 0}, expect=422)
    new(obj | {"size": 20971521}, expect=413)
    new(obj | {"filename": "../x.pdf"}, expect=422)
    path = "uploads/" + u["id"]
    for person in ("peer", "outside", "none"):
        call(token(person), path, status=(403, 404))
    call(requests.Session(), path, status=(401,))
    call(s, path + "/content", "PUT", data=b"Z" * len(data), status=(422,))
    call(s, path + "/content", "PUT", data=data + b"! ", status=(413,))
    with socket.create_connection(("127.0.0.1", 31842)) as sock:
        sock.sendall(
            (
                f"PUT /api/{path}/content HTTP/1.1\r\nHost: 127.0.0.1:31842\r\nAuthorization: "
                + s.headers["Authorization"]
                + f"\r\nContent-Length: {len(data)}\r\n\r\n"
            ).encode()
            + data[:90]
        )
    time.sleep(1)
    assert call(s, path)["state"] == "waiting"

    def put(_):
        return s.put(
            WEB + "/api/" + path + "/content", data=data, timeout=20
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(put, range(2)))
    assert codes == [200, 409], codes
    results = [call(s, path)]
    for kind in ["pdf", "docx", "large"]:
        data = document(2, "docx" if kind == "docx" else "pdf")
        if kind == "large":
            data += bytes(20 * 1024 * 1024 - len(data))
        obj = spec(lib, cid, data, "sample.docx" if kind == "docx" else "sample.pdf")
        u = new(obj)
        results.append(call(s, "uploads/" + u["id"] + "/content", "PUT", data=data))
    for row in results:
        assert (
            row["sha256"] == row["spec"]["sha256"]
            and row["state"] == "staged"
            and "object_key" not in row
        )
    assert not call(s, "contracts/" + cid)["versions"]
    save("stage1", results)
    print("stage1", codes, [r["spec"]["size"] for r in results])


if __name__ == "__main__":
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    if sys.argv[1] == "baseline":
        result = [legacy(s, lib, document(i)) for i in range(3)]
        print(result)
        save("baseline", result)
    else:
        first(s, lib)
