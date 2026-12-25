"""Deterministic input order. Use a fresh namespace and artifact directory per trial."""

import argparse
import csv
import json
import time
import uuid
from hashlib import sha256
from io import BytesIO, StringIO

import requests
from lab import LAB, fresh_library
from probe import WEB, call, create, document, key, pdf, spec, token, wait
from single import review, stage, submit, verify

HEADER = [
    "row_key",
    "mode",
    "filename",
    "number",
    "title",
    "kind",
    "contract_id",
    "expected_version_no",
    "party_a",
    "party_b",
    "amount",
    "currency",
    "signed_on",
    "expires_on",
]
SEED = 20261220


def manifest(lib, items):
    buf = StringIO()
    out = csv.writer(buf)
    out.writerow(HEADER)
    files = []
    for row in items:
        out.writerow([row.get(k, "") for k in HEADER])
        files.append({k: row[k] for k in ("filename", "size", "sha256")})
    return {"library_id": lib, "csv": buf.getvalue(), "files": files}


def make(row, prefix, data, cid="", kind="pdf"):
    info = {
        "row_key": f"R{row:03}",
        "filename": f"case-{row}." + ("docx" if kind in {"docx", "reject"} else "pdf"),
        "size": len(data),
        "sha256": sha256(data).hexdigest(),
        "category": kind,
        "mode": "append" if cid else "create",
    }
    if cid:
        return info | {"contract_id": cid, "expected_version_no": 1}
    return info | {
        "number": f"{prefix}-{row}",
        "title": f"示例采购合同 {row}",
        "kind": "procurement",
        "party_a": "星禾合成有限公司",
    }


def confirm(s, payload, h):
    batch = call(s, "imports?limit=100", "POST", headers=h, json=payload)
    assert not any(it.get("issue") for it in batch["items"]), [
        (it["row_key"], it.get("issue")) for it in batch["items"] if it.get("issue")
    ]
    path = "imports/" + batch["id"]
    result = call(
        s, path + "/confirm?limit=100", "POST", json={"digest": batch["digest"]}
    )
    assert result["confirmed"] and len(result["items"]) == len(payload["files"])
    return path, result


def demo(s, lib):
    cid = ""
    records = []
    for i, kind in enumerate(["pdf", "docx"], 1):
        data = document(i, kind)
        payload = manifest(lib, [make(i, uuid.uuid4().hex, data, cid, kind)])
        h = key()
        path, batch = confirm(s, payload, h)
        up = "uploads/" + batch["items"][0]["upload_id"]
        call(s, up + "/content", "PUT", data=data)
        from async_client import bulk, enqueue
        from async_lost import lose

        bp, decision = bulk(s, batch)
        if i == 2:
            lose(s, up.split("/")[1], decision, batch["id"])
        else:
            enqueue(s, bp, decision)
        first = submit(s, up)
        cid = first["contract_id"]
        assert first["number"] == i
        assert wait(s, cid, first["version_id"])["state"] == "ready"
        verify(s, first, data)
        assert submit(s, up)["task_id"] == first["task_id"]
        assert confirm(s, payload, h)[1]["counts"] == {"ready": 1}
        text = call(
            s,
            "contracts/full-text",
            "POST",
            json={
                "contract_ids": [cid],
                "version_id": first["version_id"],
                "question": "付款",
            },
        )
        assert text["rows"][0]["version_id"] == first["version_id"]
        records.append([path, first, text])
    detail = call(s, "contracts/" + cid)
    assert len(detail["versions"]) == 2 and detail["current_version_no"] == 2
    from probe import save

    save("two-files", records)
    print("demo ready, 2 versions and citations, stable replay")


def write(folder, name, data):
    (folder / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), "utf8"
    )


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_text("utf8"))


def prepare(s, lib, folder):
    prefix = "LAB-" + folder.name
    cases = []
    # 50 + 20 PDFs, 10 + 5 DOCX, five each of scan, reuse and rejection.
    for i in range(1, 101):
        append = 51 <= i <= 70 or 81 <= i <= 95 or i >= 99
        cid = ""
        base = b""
        old = {}
        if append:
            cid = create(s, lib)
            base = document(f"{SEED}-base-{i}")
            seed = submit(s, stage(s, spec(lib, cid, base, "base.pdf"), base))
            old = {"id": seed["version_id"], "task": {"id": seed["task_id"]}}
            (folder / f"baseline-{i}.pdf").write_bytes(base)
        if i <= 70:
            kind = "pdf"
            data = document(f"{SEED}-new-{i}")
            if i <= 3:
                f = BytesIO()
                lines = [
                    "星禾合成有限公司",
                    [
                        "甲方应在30日内支付货款。",
                        "甲方应在验收合格且收到发票后15日内付款。",
                        "甲方应于签约后10日内付款。",
                    ][i - 1],
                ]
                if i != 3:
                    lines.append("违约责任：逾期付款，每日按欠款的千分之一支付违约金。")
                pdf(f, [lines], browser_preview=True)
                data = f.getvalue()
        elif i <= 85:
            kind = "docx"
            data = document(f"{SEED}-docx-{i}", kind)
        elif i <= 90:
            kind = "scan"
            data = document(i, kind)
        elif i <= 95:
            kind = "reuse"
            data = base
        else:
            kind = "reject"
            data = b"PK\x03\x04invalid package " + str(i).encode()
        row = make(i, prefix, data, cid, kind)
        row.update(
            initial=1 if append else 0,
            old=old.get("id"),
            old_task=old.get("task", {}).get("id"),
            expected="failed"
            if i > 95
            else "awaiting_review"
            if kind == "scan"
            else "ready",
            location="paragraph"
            if kind == "docx"
            else None
            if kind == "reject"
            else "page",
        )
        (folder / row["filename"]).write_bytes(data)
        cases.append(row)
    write(folder, "expected", cases)
    payload = manifest(lib, cases)
    (folder / "manifest.csv").write_text(payload["csv"], encoding="utf8", newline="")
    write(folder, "request", {"payload": payload, "headers": key()})
    for row in reversed(cases):
        if row["initial"]:
            assert wait(s, row["contract_id"], row["old"])["state"] == "ready"
    print("37 pre-existing versions ready", flush=True)


def current(s, path):
    return call(s, path + "/items?limit=100")


def settle(s, path, folder, label):
    metrics = []
    start = time.perf_counter()
    for _ in range(360):
        batch = current(s, path)
        assert sum(batch["counts"].values()) == 100
        metrics.append([time.time(), batch["counts"]])
        if all(k in {"ready", "failed", "awaiting_review"} for k in batch["counts"]):
            break
        time.sleep(1.2)
    write(folder, label + "-timeline", metrics)
    write(folder, label, batch)
    print(
        label,
        batch["counts"],
        "poll seconds",
        round(time.perf_counter() - start, 2),
        flush=True,
    )
    return batch


def backoff(s, path, method, attempts, *, trace=None, **kwargs):
    # Mirror uploads.ts. Retry 429 only for transfer, delegation or dispatch.
    # Keep wall time for cross-request correlation and monotonic durations.
    phase = path.split("?")[0].rsplit("/", 1)[-1]
    retryable = phase in ("content", "dispatch", "delegations", "delegation")
    for index in range(3):
        entry = {
            "phase": phase,
            "start": time.time(),
            "attempt": index + 1,
            "wait": 0.0,
        }
        if trace is not None:
            trace.append(entry)
        begin = time.perf_counter()
        try:
            res = s.request(method, WEB + "/api/" + path, timeout=100, **kwargs)
        except requests.Timeout:
            entry["status"] = "timeout"
            raise
        except requests.RequestException:
            entry["status"] = "error"
            raise
        finally:
            entry["elapsed"] = time.perf_counter() - begin
        entry["status"] = res.status_code
        attempts.append(res.status_code)
        if res.status_code != 429 or not retryable or index == 2:
            return res
        wait_start = time.perf_counter()
        time.sleep(2 * (index + 1))
        entry["wait"] = time.perf_counter() - wait_start


def check(s, folder):
    path = read(folder, "batch")["path"]
    expected = read(folder, "expected")
    from measure import Monitor, snapshot

    with Monitor(folder, "processing"):
        before = settle(s, path, folder, "before")
    snapshot(folder, "before")
    assert before["counts"] == {"ready": 90, "awaiting_review": 5, "failed": 5}
    for it, row in zip(before["items"], expected, strict=True):
        assert it["state"] == row["expected"] and it["row_key"] == row["row_key"]
        if it["state"] == "awaiting_review":
            assert (
                call(s, "contracts/" + row["contract_id"])["current_version_id"]
                == row["old"]
            )
            root = verify(s, it["receipt"], (folder / row["filename"]).read_bytes())
            review(s, root)
    after = settle(s, path, folder, "after")
    snapshot(folder, "after")
    assert after["counts"] == {"ready": 95, "failed": 5} and after["registered"] == 95
    reconcile(s, folder)


def reconcile(s, folder):
    expected = read(folder, "expected")
    request = read(folder, "request")
    path = read(folder, "batch")["path"]
    after = current(s, path)
    assert after["counts"] == {"ready": 95, "failed": 5}
    # Reconfirming and replaying every accepted operation must preserve IDs.
    assert (
        call(s, path + "/confirm?limit=100", "POST", json={"digest": after["digest"]})[
            "items"
        ]
        == after["items"]
    )
    assert (
        call(
            s,
            "imports?limit=100",
            "POST",
            json=request["payload"],
            headers=request["headers"],
        )["id"]
        == after["id"]
    )
    evidence = []
    for it, row in zip(after["items"], expected, strict=True):
        if row["category"] == "reject":
            assert it["issue"] == "invalid_content" and not it.get("receipt")
            if row["initial"]:
                assert (
                    call(s, "contracts/" + row["contract_id"])["latest_version_no"] == 1
                )
            else:
                assert call(s, "contracts?number=" + row["number"])["total"] == 0
            continue
        rec = it["receipt"]
        assert rec["current"] and rec["reused"] == (row["category"] == "reuse")
        if row["initial"]:
            assert rec["contract_id"] == row["contract_id"]
        if rec["reused"]:
            assert rec["version_id"] == row["old"] and rec["task_id"] == row["old_task"]
        assert rec["number"] == row["initial"] + int(not rec["reused"])
        root = verify(s, rec, (folder / row["filename"]).read_bytes())
        assert submit(s, "uploads/" + it["upload_id"]) == rec
        time.sleep(0.025)
        evidence.append(
            {
                "root": root,
                "sha256": row["sha256"],
                "upload": it["upload_id"],
                "receipt": rec,
            }
        )
    write(folder, "verified", evidence)
    from measure import snapshot

    snapshot(folder, "replayed")
    print("verified downloads, tasks, versions, receipts", len(evidence), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="For asynchronous imports use async_hundred.py <sample> [--shared]."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo")
    commands.add_parser("prepare")
    for action in ("check", "reconcile"):
        commands.add_parser(action).add_argument("folder")
    args = parser.parse_args()
    s = token("writer")
    if args.command == "demo":
        demo(s, fresh_library())
    elif args.command == "prepare":
        lib = fresh_library()
        folder = LAB / ("hundred-" + str(time.time_ns()))
        folder.mkdir()
        print(folder.name, flush=True)
        prepare(s, lib, folder)
    else:
        folder = LAB / args.folder
        {"check": check, "reconcile": reconcile}[args.command](s, folder)
