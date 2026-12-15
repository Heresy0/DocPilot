"""Synthetic renewal cases and assertions for the disposable HTTP stack."""

import hashlib
import unicodedata
from pathlib import Path

from scripts.development.demo import pdf

PARTY = "雨洲联测通信有限公司"
CASE_TERMS = (
    ("RN-CI-001", 1, 25, 4, "本合同期限届满后不自动续约，继续合作须双方另行签署书面协议。"),
    ("RN-CI-001", 2, 35, 3, "任一方未于到期前30日书面通知不续约的，本合同自动续约十二个月。"),
    ("RN-CI-002", 1, 45, 3, "期满如需续签，乙方须提前60日提出书面申请并经双方书面同意。"),
    ("RN-CI-003", 1, 15, None, None),
)


def write_corpus(root):
    """Create four independent PDFs in publication order for `_upload_cases`."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    cases = []
    for number, version, payment_days, renewal_page, renewal in CASE_TERMS:
        title = f"续约联测合成服务合同 {number}"
        filename = f"{number}-V{version}.pdf"
        payment = f"甲方应在收到发票后{payment_days}日内完成付款。"
        fields = {"party_a": PARTY, "party_b": "雁泽联测服务有限公司", "amount": "70000.00",
                  "currency": "CNY", "signed_on": "2026-12-01", "expires_on": "2027-12-31"}
        pages = [[title, f"合同编号：{number}", f"版本：{version}", f"甲方：{fields['party_a']}",
                  f"乙方：{fields['party_b']}", "到期日期：2027-12-31"], ["付款安排", payment]]
        if renewal_page == 4:
            pages.append(["服务范围", "乙方负责整理设备检查记录。"])
        pages.append(["服务期限", renewal or "合同到期后，应移交此前保管的文件。"])
        source = root / filename
        pdf(source, pages)
        cases.append({"number": number, "version": version, "title": title, "filename": filename, "kind": "service",
                      "fields": fields, "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                      "renewal": {"page": renewal_page, "text": renewal} if renewal else None,
                      "payment": {"page": 2, "text": payment}})
    return cases


def _request(session, method, url, *, status=200, **kwargs):
    response = session.request(method, url, timeout=(3, 25), allow_redirects=False, **kwargs)
    if response.status_code != status:
        raise RuntimeError(f"{method} {response.request.path_url}: expected HTTP {status}, got {response.status_code}")
    return response


def _expect_row(row, case, version_id, topic, retrieval_mode):
    assert (row["version_id"], row["version"]) == (version_id, case["version"]), case["filename"]
    reference = case[topic]
    if reference is None:
        assert row["status"] == "insufficient_evidence" and row["summary"] is None and row["evidence"] == [], row
        return

    text = unicodedata.normalize("NFKC", reference["text"])
    assert row["status"] == "evidence" and row["retrieval_mode"] == retrieval_mode, row
    assert row["summary"] and row["summary"]["text"] == text, row
    assert any(quote["page"] == reference["page"] and quote["chunk_id"] == row["summary"]["chunk_id"]
               and text in quote["text"] for quote in row["evidence"]), row


def verify_cases(session, api, workspace, contracts, versions, cases, *, retrieval_mode, expect_assisted):
    """Check current and historical citations, missing evidence, and source bytes."""
    api = api.rstrip("/")
    workspace = Path(workspace)

    def compare(payload, topic):
        body = _request(session, "POST", f"{api}/contracts/compare", json=payload).json()
        assert body["scope"]["topic"] == topic and not body["truncated"], body
        assert body["analysis_mode"] == ("model_assisted" if expect_assisted else "extractive"), body
        return body

    latest = {}
    for case in cases:
        latest[case["number"]] = case
    current = compare({"question": f"对比与{PARTY}签订的合同续约条件和书面通知期限。"}, "renewal")
    assert current["scope"]["party"] == PARTY and current["count"] == len(latest), current
    rows = {row["contract_id"]: row for row in current["rows"]}
    assert len(current["rows"]) == len(latest) and set(rows) == {contracts[number] for number in latest}, rows
    for number, case in latest.items():
        _expect_row(rows[contracts[number]], case, versions[(number, case["version"])], "renewal", retrieval_mode)

    first = cases[0]
    number = first["number"]
    contract_id = contracts[number]
    first_version = versions[(number, first["version"])]
    pinned = {"contract_ids": [contract_id], "version_id": first_version}
    historical = compare({"question": "合同是否自动续约？", **pinned}, "renewal")
    assert historical["count"] == 1 and len(historical["rows"]) == 1
    assert historical["rows"][0]["contract_id"] == contract_id
    _expect_row(historical["rows"][0], first, first_version, "renewal", retrieval_mode)

    for case, scope in ((latest[number], {"contract_ids": [contract_id]}), (first, pinned)):
        payment = compare({"question": "如何支付合同款？", **scope}, "payment")
        assert payment["count"] == 1 and len(payment["rows"]) == 1
        assert payment["rows"][0]["contract_id"] == contract_id
        _expect_row(payment["rows"][0], case, versions[(number, case["version"])], "payment", retrieval_mode)

    mixed = _request(session, "POST", f"{api}/contracts/compare",
                     json={"question": "对比支付期限和续约条件", "contract_ids": [contract_id]}).json()
    mixed_row, = mixed["rows"]
    assert mixed["scope"]["topics"] == ["payment", "renewal"] and mixed_row["contract_id"] == contract_id, mixed
    active = latest[number]
    for result in mixed_row["topics"]:
        _expect_row({**result, "version": mixed_row["version"], "version_id": mixed_row["version_id"]},
                    active, versions[(number, active["version"])], result["topic"], retrieval_mode)
    another = next(other for other in latest if other != number)
    _request(session, "POST", f"{api}/contracts/compare", status=404,
             json={"question": "续约条件是什么？", "contract_ids": [contracts[another]], "version_id": first_version})

    for case in cases:
        number = case["number"]
        version = versions[(number, case["version"])]
        response = _request(session, "GET", f"{api}/contracts/{contracts[number]}/versions/{version}/file")
        assert hashlib.sha256(response.content).hexdigest() == case["sha256"], case["filename"]
        assert response.content == (workspace / case["filename"]).read_bytes(), case["filename"]

    return {"archives": len(latest), "pdf_versions": len(cases), "pdf_hashes_verified": len(cases),
            "renewal_exact_current": sum(case["renewal"] is not None for case in latest.values()),
            "renewal_exact_historical": 1, "renewal_missing": sum(case["renewal"] is None for case in latest.values()),
            "payment_exact_current": 1, "payment_exact_historical": 1, "mixed_topic_exact": True,
            "wrong_historical_owner_rejected": True, "retrieval_mode": retrieval_mode,
            "model_assisted_for_both_topics": expect_assisted}
