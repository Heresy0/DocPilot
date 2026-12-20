"""Finite synthetic workload for the isolated SSH overlay. No free-form prompts or real files."""
import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from docx import Document
from PIL import Image, ImageDraw, ImageFont


def specimen(number, scan):
    stream = io.BytesIO()
    if scan:
        lines = [f"SYNTHETIC CONTRACT {number}", "FOR SYSTEM TESTS ONLY",
                 "Buyer: Example Buyer", "Seller: Example Supplier",
                 "Payment is due within 30 days after acceptance.",
                 "The supplier shall provide an invoice."]
        image = Image.new("RGB", (1240, 1754), "white")
        draw = ImageDraw.Draw(image)
        for i, line in enumerate(lines):
            draw.text((90, 150 + i*90), line, font=ImageFont.load_default(size=37), fill="black")
        image.save(stream, "PDF", resolution=150)
        return stream.getvalue(), "pdf", "application/pdf", "\n".join(lines)
    document = Document()
    document.add_heading(f"虚构验收合同 {number}", level=1)
    document.add_paragraph("本文件仅用于系统联测。甲方为示例采购方，乙方为示例服务方。")
    document.add_paragraph("第一条 付款期限。甲方应当在项目验收合格后30日内向乙方支付全部合同价款。")
    document.add_paragraph("第二条 履行义务。乙方应提供对应的服务记录和发票，双方应签署验收单。")
    document.add_paragraph("第三条 违约责任。逾期付款的，甲方应按未付金额每日万分之三支付违约金。")
    document.save(stream)
    return stream.getvalue(), "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ""


def exercise(token, origin):
    assert origin == "http://127.0.0.1:18112"
    local = threading.local()
    totals = []
    start = time.monotonic
    def call(method, path, status=200, **kwargs):
        if not hasattr(local, "http"):
            local.http = requests.Session()
            local.http.trust_env = False
            local.http.headers["Authorization"] = "Bearer " + token
        response = local.http.request(method, origin + "/api/" + path, **kwargs,
                                      timeout=(5, 50), allow_redirects=False)
        totals.append(response.status_code)
        if response.status_code != status:
            raise RuntimeError(f"Unexpected {method} HTTP {response.status_code} at {path.split('/')[0]}")
        return response

    def ms(t):
        return round(1000 * (start() - t), 1)

    libs = call("GET", "contract-libraries").json()
    library = next(item["id"] for item in libs if item["permission"] == "admin")
    assert call("GET", "contracts").json()["total"] == 0

    def upload(number, fixture, barrier=None):
        raw, suffix, mime, transcription = fixture
        if barrier:
            barrier.wait(timeout=10)
        begin = start()
        contract = call("POST", "contracts", 201, json=dict(
            library_id=library, number=number, title="虚构验收合同 " + number, kind="service")).json()["id"]
        path = "contracts/" + contract + "/versions"
        t = start()
        result = call("POST", path, 202, files={"file": (number + "." + suffix, raw, mime)}).json()
        output = {"bytes": len(raw), "accepted_ms": ms(t)}
        path += "/" + result["id"]
        task = "contract-tasks/" + result["task"]["id"]
        reviewed = False
        while start() - begin < 100:
            state = call("GET", task).json()
            if state["status"] == "succeeded":
                break
            if state["status"] == "failed":
                raise RuntimeError("Synthetic processing failed at " + state["stage"])
            if state["status"] == "awaiting_review" and not reviewed:
                assert transcription
                output["review_ms"] = ms(begin)
                pages = call("GET", path + "/ocr-review").json()["pages"]
                assert len(pages) == 1 and pages[0]["page"] == 1 and pages[0]["text"].strip()
                output["recognized_30"] = "30" in pages[0]["text"]
                # Supply the known text of our generated page only.
                call("POST", path + "/ocr-review", 202, json={"pages": [dict(page=1, text=transcription)]})
                reviewed = True
            time.sleep(0.25)
        else:
            raise RuntimeError("Synthetic upload did not publish")
        output.update(ready_ms=ms(begin), attempts=state["attempts"])
        assert bool(transcription) == reviewed
        assert call("GET", path + "/file").content == raw
        return contract, output

    def query(contract, question, barrier=None):
        if barrier:
            barrier.wait(timeout=10)
        t = start()
        response = call("POST", "contracts/compare", json={"question": question,
                                                           "contract_ids": [contract]}).json()
        elapsed = ms(t)
        assert response["count"] == 1 and len(response["rows"]) == 1
        row = response["rows"][0]
        assert row["contract_id"] == contract and row["status"] == "evidence"
        assert any("30" in item["text"] for item in row["evidence"])
        return {"ms": elapsed, "mode": row["retrieval_mode"]}

    for iteration in range(1, 4):
        tag = f"SYN-ACCEPT-{iteration}"
        samples = [specimen(tag + kind, kind == "-O") for kind in ("-T", "-O", "-M")]
        count = len(totals)
        t = start()
        target, ordinary = upload(tag + "-T", samples[0])
        print("sample", iteration, "upload", json.dumps(ordinary), flush=True)
        questions = ["查询付款期限", "合同付款期限是多久", "请比较付款期限"]
        question = questions[iteration - 1]
        for case, text in (("first", question), ("repeat", question),
                           ("variant", ("付款期限如何约定", "比较付款期限", "查找付款期限")[iteration - 1])):
            print("sample", iteration, case, json.dumps(query(target, text)), flush=True)
        _, scanned = upload(tag + "-O", samples[1])
        print("sample", iteration, "scan", json.dumps(scanned), flush=True)
        barrier = threading.Barrier(2)
        mixed_start = start()
        with ThreadPoolExecutor(max_workers=2) as pool:
            write = pool.submit(upload, tag + "-M", samples[2], barrier)
            search = pool.submit(query, target, question, barrier)
            mixed = {"write": write.result()[1], "read": search.result(), "pair_ms": ms(mixed_start)}
        print("sample", iteration, "mixed", json.dumps(mixed), flush=True)
        print("sample", iteration, "round", json.dumps({"elapsed_ms": ms(t), "http": len(totals)-count,
              "limited": totals[count:].count(429)}), flush=True)
    assert call("GET", "contracts").json()["total"] == 9
    print("Completed 9 synthetic uploads, 3 OCR reviews, 12 comparisons, 9 verified downloads", flush=True)
