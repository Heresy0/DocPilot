"""Exercise the writer fence through the gateway and directly on the Go and Python ports."""

import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from lab import run, sql
from probe import WEB, call, create, document, key, save, spec, token, wait
from single import review, stage, submit, verify


def mode(target):
    run(["mode", "paused"])
    run(["mode", target])
    assert sql("SELECT mode FROM uploads.writer") == target


def direct(s, cid):
    code = """
import json,sys,httpx
bearer,cid=json.load(sys.stdin)
with httpx.Client(trust_env=False,timeout=10,headers={"Authorization":bearer}) as c:
    old=c.post("http://api:8000/api/contracts/"+cid+"/versions",files={"file":("a.pdf",b"invalid")})
    new=c.post("http://uploads:8080/api/uploads",json={})
    disabled=c.post("http://api:8000/internal/v1/uploads/register")
    print(json.dumps([old.status_code,new.status_code,disabled.status_code]))
"""
    return json.loads(
        run(
            ["exec", "-T", "api", "python", "-c", code],
            capture=True,
            stdin=json.dumps([s.headers["Authorization"], cid]),
        )
    )


def bad_docx(name):
    f = BytesIO()
    with ZipFile(BytesIO(document("test", "docx"))) as original, ZipFile(f, "w") as z:
        for part in original.infolist():
            body = original.read(part)
            if name == "doctype" and part.filename == "[Content_Types].xml":
                body = body.replace(b"?>", b"?><!DOCTYPE Types>", 1)
            if name == "manifest" and part.filename == "_rels/.rels":
                body = body.replace(b"word/document.xml", b"word/absent.xml")
            z.writestr(part, body)
        if name not in ("doctype", "manifest"):
            z.writestr(name, b"bad")
    return f.getvalue()


def samples():
    pdf = document("rules")
    yield (
        "positive.pdf",
        pdf,
        {
            "party_a": " 示例 ",
            "currency": "CNY",
            "amount": "99.99",
            "signed_on": "2026-01-01",
        },
        202,
    )
    yield ("positive.docx", document("positive", "docx"), {}, 202)
    yield ("forged.pdf", b"this is not a PDF", {}, 422)
    yield ("empty.pdf", b"", {}, 422)
    yield ("truncated.pdf", b"%PDF-", {}, 422)
    for n in (
        "word/vbaProject.bin",
        "word/VbaData.xml",
        "word/../out.bin",
        "WORD/Document.XML",
        "doctype",
        "manifest",
    ):
        yield (n.split("/")[-1] + ".docx", bad_docx(n), {}, 422)
    for fields in [
        {"signed_on": "2026-02-29"},
        {"signed_on": "2026-01-02", "expires_on": "2026-01-01"},
        {"amount": "1"},
        {"amount": "0.001", "currency": "USD"},
        {"amount": "-1", "currency": "USD"},
        {"party_a": " "},
        {"amount": "10000000000000000", "currency": "EUR"},
        {"currency": "cny"},
        {"currency": "BAD!"},
        {"extra": "x"},
    ]:
        yield ("invalid.pdf", pdf, fields, 422)


def parity(s, lib, fixtures, go):
    cid = create(s, lib)
    latest = 0
    codes = []
    for filename, data, fields, expected in fixtures:
        if go:
            obj = spec(lib, cid, data, filename, latest)
            obj["target"]["fields"] = fields
            r = s.post(WEB + "/api/uploads", json=obj, headers=key(), timeout=30)
            if r.ok:
                path = WEB + "/api/uploads/" + r.json()["id"]
                r = s.put(path + "/content", data=data, timeout=30)
                if r.ok:
                    r = s.post(path + "/submit", timeout=30)
        else:
            r = s.post(
                f"{WEB}/api/contracts/{cid}/versions",
                files={"file": (filename, data)},
                data={"fields": json.dumps(fields)},
                timeout=30,
            )
        assert r.status_code == expected, (
            filename,
            list(fields),
            r.status_code,
            expected,
        )
        codes.append([filename, list(fields), sha256(data).hexdigest(), r.status_code])
        if r.ok:
            vid = r.json()["receipt"]["version_id"] if go else r.json()["id"]
            assert wait(s, cid, vid)["state"] == "ready"
            latest += 1
    assert call(s, "contracts/" + cid)["latest_version_no"] == latest == 2
    return codes


def fallback(s, lib):
    cid = create(s, lib)
    refs = []
    for n, kind in enumerate(["pdf", "scan"]):
        data = document("fallback", kind)
        v = call(
            s, f"contracts/{cid}/versions", "POST", files={"file": ("sample.pdf", data)}
        )
        row = wait(s, cid, v["id"])
        root = verify(
            s,
            {"contract_id": cid, "version_id": v["id"], "task_id": v["task"]["id"]},
            data,
        )
        if n:
            assert (
                row["state"] == "awaiting_review"
                and call(s, "contracts/" + cid)["current_version_id"] == refs[0]
            )
            review(s, root)
            assert wait(s, cid, v["id"])["state"] == "ready"
        refs.append(v["id"])
    hit = call(
        s,
        "contracts/full-text",
        "POST",
        json={"question": "付款", "contract_ids": [cid], "version_id": refs[0]},
    )
    assert hit["count"] > 0 and hit["rows"][0]["version_id"] == refs[0]
    return refs


def check():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    cid = create(s, lib)
    fixtures = list(samples())
    results = {}
    data = document("cutover")
    path = stage(s, spec(lib, cid, data), data)
    record = submit(s, path)
    results["go"] = direct(s, cid)
    assert results["go"] == [409, 422, 404], results
    results["go_rules"] = parity(s, lib, fixtures, True)
    run(["mode", "paused"])
    results["paused"] = direct(s, cid)
    assert results["paused"] == [409, 409, 404]
    run(["mode", "legacy"])
    results["legacy"] = direct(s, cid)
    assert results["legacy"] == [422, 409, 404], results["legacy"]
    assert call(s, path)["receipt"]["version_id"] == record["version_id"]
    call(s, path + "/submit", "POST", status=(409,))
    call(
        s,
        "uploads",
        "POST",
        headers=key(),
        json=spec(lib, cid, data, no=1),
        status=(409,),
    )
    results["legacy_rules"] = parity(s, lib, fixtures, False)
    assert results["go_rules"] == results["legacy_rules"]
    results["fallback"] = fallback(s, lib)
    save("cutover", results)
    print(
        "three mutually exclusive modes, identical decisions",
        len(fixtures),
        "legacy OCR and citations",
    )


if __name__ == "__main__":
    check()
