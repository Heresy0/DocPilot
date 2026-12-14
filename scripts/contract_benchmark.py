"""Generate independent synthetic contracts and score the application endpoints."""

import argparse
import hashlib
import json
import unicodedata
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID

from scripts.contract_demo import pdf


SUITE = "contract-payment-benchmark-v1"
COMPANIES = (
    ("A", "云砾数字有限公司", "北汀供应有限公司"),
    ("B", "云砾数字（北京）有限公司", "春屿装备有限公司"),
    ("C", "远栈运维有限公司", "梧汀工业有限公司"),
    ("D", "闻瓦设备有限公司", "暮泽工具有限公司"),
    ("E", "木港服务有限公司", "星渡制造有限公司"),
)
TERMS = (
    ("100000.00", "CNY", "2028-01-01"),
    ("99999.99", "CNY", "2027-12-31"),
    ("200000.00", "USD", "2028-01-01"),
    ("300000.00", "CNY", "2028-01-15"),
    ("100001.00", "CNY", "2028-01-31"),
    ("101000.00", "CNY", "2028-02-01"),
    ("0.00", "CNY", "2028-01-01"),
    ("129999.12", "CNY", "2028-01-20"),
    ("150000.00", "EUR", "2028-01-11"),
    (None, None, None),
)
HISTORIES = ("CB-A01", "CB-B01", "CB-C01", "CB-D01", "CB-E01", "CB-A06")


def _payment_case(slot, days):
    """Authored contract language with its independently labeled operative quotes."""
    clauses = {
        1: (f"甲方收到合规发票并完成核验后，应于{days}日内支付全部货款。",),
        2: (f"货物验收合格之日起{days}个工作日内，甲方通过银行转账支付货款。",),
        3: ("合同签署后，甲方应支付合同价款的百分之二十作为首期款。",
            f"收到验收报告后{days}日内，甲方应一次性支付剩余价款。"),
        4: ("供应方应在签约后十四日内提交设备清单。",),
        5: ("双方未另行约定付款期限，订单编号只供资料归档。",),
        6: ("收到发票不代表甲方确认付款期限，商务安排另由双方磋商。",),
        7: ("甲方应以银行转账方式支付服务费，汇款备注须填写合同编号。",),
        8: (f"验收确认之日起{days}个工作日内，甲方应付清剩余尾款。",),
        9: ("双方确认每月最后一个工作日为服务结算日。",),
        10: (f"发票先由乙方开具，验收确认后于第{days}日付清。",),
    }[slot]
    # Slots 4–6 lack an operative payment condition; slot 10 still promises settlement.
    return clauses, () if slot in {4, 5, 6} else clauses


def _add_pdf(output, versions, labels, *, number, version, scope, parties, terms, clauses, operative, slot):
    party_a, party_b = parties
    amount, currency, expiry = terms
    kind = "procurement" if slot % 2 else "service"
    title = f"{'工业耗材采购' if kind == 'procurement' else '设备巡检服务'}合同 {number}"
    pages = [[title, f"合同编号：{number}", f"甲方：{party_a}", f"乙方：{party_b}",
              *([f"合同金额：{amount} {currency}"] if amount is not None else []),
              "签署日期：2027-11-10", *([f"到期日期：{expiry}"] if expiry else [])]]
    # Different pages separate the operative terms from unrelated schedule text.
    if slot % 3 == 1:
        pages.append(["交接安排", "交付后十四日内须确认交接台账。"])
    quotes = []
    for clause in clauses:
        pages.append(["履行约定", clause, "双方按本合同留存书面凭证。"])
        if clause in operative:
            quotes.append({"page": len(pages), "text": clause})
    filename = f"{number}-V{version}.pdf"
    path = output / filename
    pdf(path, pages)
    versions.append({"filename": filename, "number": number, "version": version, "title": title, "scope": scope,
                     "kind": kind, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "fields": {
                         "party_a": party_a, "party_b": party_b, "amount": amount, "currency": currency,
                         "signed_on": "2027-11-10", "expires_on": expiry,
                     }})
    labels[f"{number}-V{version}"] = {"quotes": quotes, "pages": ["\n".join(page) for page in pages]}


def _gold_queries(current):
    queries = []

    def add(name, method, endpoint, payload, numbers=(), *, status=200, historically=None, truncated=False):
        queries.append({"id": name, "method": method, "endpoint": endpoint, "payload": payload,
                        "expected_status": status, "expected_numbers": list(numbers), "historical": historically,
                        "expected_versions": {number: 1 if historically == number else current[number] for number in numbers},
                        "truncated": truncated})

    def compare(name, payload, numbers=(), **kwargs):
        add(name, "POST", "compare", {"question": "比较合同的付款条件和期限。", **payload}, numbers, **kwargs)

    for code, company, supplier in COMPANIES:
        numbers = tuple(f"CB-{code}{i:02d}" for i in range(1, 11))
        compare(f"named-company-{code}", {"question": f"找出与{company}签订的合同，比较付款条件。"}, numbers)
        add(f"supplier-list-{code}", "GET", "contracts", {"party": supplier}, numbers)

    add("company-similar-name", "GET", "contracts", {"party": "云砾数字"})
    compare("company-internal-spacing", {"party": "云砾 数字有限公司"}, tuple(f"CB-A{i:02d}" for i in range(1, 11)))
    compare("unknown-company", {"question": "找出与不存在的验收企业签订的合同，比较付款期限。"})

    company_a = {"party": COMPANIES[0][1]}
    jan = {"expires_from": "2028-01-01", "expires_to": "2028-01-31"}
    add("amount-date-inclusive", "GET", "contracts", {**company_a, **jan,
        "minimum_amount": "100000.00", "currency": "CNY"}, ("CB-A01", "CB-A04", "CB-A05", "CB-A08"))
    compare("amount-min-plus-cent", {**company_a, **jan, "minimum_amount": "100000.01", "currency": "CNY"},
            ("CB-A04", "CB-A05", "CB-A08"))
    compare("currency-usd", {**company_a, **jan, "minimum_amount": "100000.00", "currency": "USD"}, ("CB-A03",))
    add("expiry-date-boundaries", "GET", "contracts", {**company_a, **jan},
        ("CB-A01", "CB-A03", "CB-A04", "CB-A05", "CB-A07", "CB-A08", "CB-A09"))
    add("zero-amount", "GET", "contracts", {**company_a, "expires_from": "2028-01-01",
        "expires_to": "2028-01-01", "minimum_amount": "0", "currency": "CNY"}, ("CB-A01", "CB-A07"))
    add("minimum-missing-currency", "GET", "contracts", {"minimum_amount": "100000"}, status=422)
    compare("reversed-date-range", {"expires_from": "2028-02-01", "expires_to": "2028-01-01"}, status=422)

    for number in HISTORIES:
        compare(f"historic-{number}", {"contract_numbers": [number], "historical_number": number}, (number,), historically=number)
        compare(f"current-{number}", {"contract_numbers": [number]}, (number,))
    compare("history-ambiguous", {"contract_numbers": ["CB-A01", "CB-B01"], "historical_number": "CB-A01"}, status=422)
    compare("not-a-payment-question", {"question": "请比较签字人的责任。", "contract_numbers": ["CB-A01"]}, status=422)

    visible = tuple(current)
    add("all-authorized-archives", "GET", "contracts", {"limit": 100}, visible)
    compare("capped-authorized-comparison", {}, visible, truncated=True)
    compare("ignore-denied-selections", {"contract_numbers": ["CB-A02", "CB-HIDDEN", "CB-FOREIGN"]}, ("CB-A02",))
    compare("deny-foreign-history", {"contract_numbers": ["CB-FOREIGN"], "historical_number": "CB-FOREIGN"}, status=404)
    for number in ("CB-HIDDEN", "CB-FOREIGN"):
        add(f"deny-detail-{number}", "GET", "detail", {"contract_number": number}, status=404)
        add(f"deny-file-{number}", "GET", "file", {"contract_number": number, "version": 1}, status=404)
    for number, version in (("CB-A01", 1), ("CB-A01", 2), ("CB-C03", 1)):
        add(f"download-{number}-V{version}", "GET", "file", {"contract_number": number, "version": version})
    return queries


def _write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def generate_corpus(output):
    """Write a deterministic corpus manifest and gold with no production data."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    versions, labels, current = [], {}, {}
    for cohort, (code, company, supplier) in enumerate(COMPANIES):
        for slot, terms in enumerate(TERMS, 1):
            number = f"CB-{code}{slot:02d}"
            args = {"number": number, "scope": "public", "parties": (company, supplier), "slot": slot}
            if number in HISTORIES:
                prior = f"甲方应在货物签收后{5 + cohort + slot}日内结清全部应付价款。"
                _add_pdf(output, versions, labels, **args, version=1, terms=("12000.00", "CNY", "2027-12-20"),
                         clauses=(prior,), operative=(prior,))
            version = 2 if number in HISTORIES else 1
            clauses, operative = _payment_case(slot, 12 + cohort * 3 + slot)
            _add_pdf(output, versions, labels, **args, version=version, terms=terms, clauses=clauses, operative=operative)
            current[number] = version
    for number, scope, days in (("CB-HIDDEN", "restricted", 4), ("CB-FOREIGN", "foreign", 83)):
        quote = f"甲方收到约定发票后，应在{days}日内完成付款。"
        _add_pdf(output, versions, labels, number=number, version=1, scope=scope,
                 parties=(COMPANIES[0][1], COMPANIES[0][2]), terms=TERMS[0], clauses=(quote,), operative=(quote,), slot=1)
    gold = {"suite": SUITE, "questions": _gold_queries(current), "versions": labels}
    _write_json(output / "manifest.json", versions)
    _write_json(output / "gold.json", gold)
    return versions, gold


def _require(response, status):
    if response.status_code != status:
        raise RuntimeError(f"expected HTTP {status}, got {response.status_code}: {response.text[:240]}")
    return response


def seed_corpus(corpus, manifest, owners, await_task):
    """Upload via ordinary endpoints. Owners map scopes to (HTTP client, library ID)."""
    bindings = {}
    for case in manifest:
        number = case["number"]
        client, library_id = owners[case["scope"]]
        if number not in bindings:
            archived = _require(client.post("/api/contracts", json={"library_id": library_id, "number": number,
                "title": case["title"], "kind": case["kind"]}), 201).json()
            bindings[number] = {"id": archived["id"], "versions": {}}
        binding = bindings[number]
        with (Path(corpus) / case["filename"]).open("rb") as upload:
            accepted = _require(client.post(f"/api/contracts/{binding['id']}/versions",
                files={"file": (case["filename"], upload, "application/pdf")},
                data={"fields": json.dumps(case["fields"], ensure_ascii=False)}), 202).json()
        if accepted["number"] != case["version"]:
            raise RuntimeError(f"Unexpected version number for {number}")
        await_task(client, accepted["task"]["id"])
        binding["versions"][case["version"]] = accepted["id"]
    return bindings


def _request(client, case, bindings):
    payload = dict(case["payload"])
    endpoint = case["endpoint"]
    if endpoint == "compare":
        numbers = payload.pop("contract_numbers", None)
        history = payload.pop("historical_number", None)
        if numbers is not None:
            payload["contract_ids"] = [bindings[number]["id"] for number in numbers]
        if history is not None:
            payload["version_id"] = bindings[history]["versions"][1]
        return client.post("/api/contracts/compare", json=payload)
    if endpoint == "contracts":
        return client.get("/api/contracts", params=payload)
    binding = bindings[payload["contract_number"]]
    path = f"/api/contracts/{binding['id']}"
    if endpoint == "file":
        path += f"/versions/{binding['versions'][payload['version']]}/file"
    return client.get(path)


def _normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _expected_span_matches_evidence(quote, sources, *, require_page):
    return any((not require_page or source.get("page") == quote["page"])
               and _normalize(quote["text"]) in _normalize(source["text"]) for source in sources)


def evaluate_corpus(client, manifest, gold, bindings):
    """Compare API responses against frozen case scope, version, evidence and PDF digests."""
    metrics = defaultdict(lambda: [0, 0])
    results = []
    by_id = {record["id"]: number for number, record in bindings.items()}
    hashes = {(case["number"], case["version"]): case["sha256"] for case in manifest}

    def count(name, passes):
        metrics[name][0] += bool(passes)
        metrics[name][1] += 1

    for question in gold["questions"]:
        response = _request(client, question, bindings)
        status_ok = response.status_code == question["expected_status"]
        count("http_status", status_ok)
        result = {"id": question["id"], "status": response.status_code, "issues": []}
        results.append(result)
        if not status_ok:
            result["issues"].append({"type": "http_status", "expected": question["expected_status"]})
            continue
        if response.status_code != 200:
            continue
        endpoint = question["endpoint"]
        if endpoint == "file":
            payload = question["payload"]
            digest_ok = hashlib.sha256(response.content).hexdigest() == hashes[payload["contract_number"], payload["version"]]
            count("file_digest", digest_ok)
            if not digest_ok:
                result["issues"].append({"type": "file_digest"})
            continue

        response_body = response.json()
        expected = set(question["expected_numbers"])
        is_compare = endpoint == "compare"
        rows = response_body["rows" if is_compare else "items"]
        numbers = [by_id.get(row["contract_id" if is_compare else "id"], "unknown-id") for row in rows]
        count_field = "count" if is_compare else "total"
        subset_ok = set(numbers) <= expected and len(numbers) == len(set(numbers))
        if question["truncated"]:
            scope_ok = subset_ok and len(numbers) == 20 and response_body.get("truncated") is True
        else:
            scope_ok = subset_ok and set(numbers) == expected and not response_body.get("truncated")
        scope_ok = scope_ok and response_body[count_field] == len(expected)
        count("scope", scope_ok)
        if not scope_ok:
            result["issues"].append({"type": "scope", "expected": sorted(expected), "actual": numbers,
                                     "total": response_body[count_field]})

        observed = dict(zip(numbers, rows, strict=True))
        for number in (numbers if question["truncated"] else sorted(expected)):
            row = observed.get(number, {})
            version = question["expected_versions"].get(number)
            if version is None:
                count("version", False)
                continue
            version_field = "version" if is_compare else "current_version_no"
            id_field = "version_id" if is_compare else "current_version_id"
            version_ok = row.get(version_field) == version and row.get(id_field) == bindings[number]["versions"][version]
            count("version", version_ok)
            if not version_ok:
                result["issues"].append({"type": "version", "number": number, "expected": version,
                                         "actual": row.get(version_field)})
            if not is_compare:
                continue
            reference = gold["versions"][f"{number}-V{version}"]
            returned = row.get("evidence", [])
            for source in returned:
                page = source.get("page")
                text = _normalize(source["text"])
                grounded = (version_ok and isinstance(page, int) and 1 <= page <= len(reference["pages"])
                            and bool(text) and text in _normalize(reference["pages"][page - 1]))
                count("citation_grounding", grounded)
                if not grounded:
                    result["issues"].append({"type": "citation_grounding", "number": number, "page": page})
            if question["truncated"]:
                continue
            if not reference["quotes"]:
                negative_ok = version_ok and row.get("status") == "insufficient_evidence" and not returned
                count("insufficient_evidence", negative_ok)
                if not negative_ok:
                    result["issues"].append({"type": "insufficient_evidence", "number": number,
                                             "actual": row.get("status")})
            else:
                for quote in reference["quotes"]:
                    text_ok = version_ok and _expected_span_matches_evidence(quote, returned, require_page=False)
                    page_ok = text_ok and _expected_span_matches_evidence(quote, returned, require_page=True)
                    count("gold_quote_recall", text_ok)
                    count("gold_page_recall", page_ok)
                    if not page_ok:
                        result["issues"].append({"type": "gold_page_recall", "number": number,
                                                 "expected_page": quote["page"], "expected_text": quote["text"]})

    return {"suite": gold["suite"], "archives": len(bindings), "pdf_versions": len(manifest), "checks": len(results),
            "clean_checks": sum(not result["issues"] for result in results),
            "metrics": {name: {"passed": passed, "total": total, "rate": round(passed / total, 4)}
                        for name, (passed, total) in sorted(metrics.items())}, "results": results}


def run_benchmark(output, *, corpus_factory=generate_corpus):
    """Evaluate against a fresh migrated database and the real PDF processing code."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, event

    from backend.app.contracts.__main__ import upgrade
    from backend.app.contracts.config import ContractSettings
    from backend.app.contracts.main import create_app
    from backend.app.contracts.worker import DocumentWorker
    from backend.app.db.bootstrap import bootstrap_initial_tenant
    from backend.app.db.models import User
    from backend.app.db.session import create_session_factory

    output = Path(output)
    corpus = output / "corpus"
    manifest, gold = corpus_factory(corpus)
    with TemporaryDirectory(prefix="db-", dir=output) as tmp:
        private = Path(tmp)
        engine = create_engine(f"sqlite:///{(private / 'contracts.sqlite').as_posix()}")

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        try:
            upgrade(engine)
            sessions = create_session_factory(engine)
            with sessions() as db:
                tenant = bootstrap_initial_tenant(db, tenant_name="合成评测租户甲", department_name="独立验收",
                    external_subject="benchmark-owner", user_name="评测写入员")
                foreign = bootstrap_initial_tenant(db, tenant_name="合成评测租户乙", department_name="独立验收",
                    external_subject="benchmark-foreign", user_name="隔离写入员")
                db.add(User(tenant_id=tenant.tenant_id, external_subject="benchmark-reader", name="评测阅读员"))
                db.commit()

            settings = ContractSettings("sqlite://", private / "originals", "https://issuer.example.test",
                                        "https://issuer.example.test/jwks", "contracts", "contracts")
            identities = {"benchmark-owner", "benchmark-foreign", "benchmark-reader"}

            def verify(token):
                if token not in identities:
                    raise RuntimeError("Unexpected synthetic identity")
                return SimpleNamespace(subject=token)

            worker = DocumentWorker(sessions, settings.storage_root)

            def await_task(client, task_id):
                if worker.run(UUID(task_id)) != "succeeded":
                    task = client.get(f"/api/contract-tasks/{task_id}").json()
                    raise RuntimeError(f"Synthetic PDF did not publish: {task}")

            app = create_app(settings, session_factory=sessions, token_verifier=SimpleNamespace(verify=verify))
            # A single lifespan keeps all request identities in the same fresh app instance.
            with TestClient(app) as transport:
                class IdentityClient:
                    def __init__(self, token):
                        self.headers = {"Authorization": f"Bearer {token}"}

                    def get(self, *args, **kwargs):
                        return transport.get(*args, headers=self.headers, **kwargs)

                    def post(self, *args, **kwargs):
                        return transport.post(*args, headers=self.headers, **kwargs)

                owner = IdentityClient("benchmark-owner")
                bindings = seed_corpus(corpus, manifest, {
                    "public": (owner, str(tenant.company_knowledge_base_id)),
                    "restricted": (owner, str(tenant.department_knowledge_base_id)),
                    "foreign": (IdentityClient("benchmark-foreign"), str(foreign.company_knowledge_base_id)),
                }, await_task)
                report = evaluate_corpus(IdentityClient("benchmark-reader"), manifest, gold, bindings)
        finally:
            engine.dispose()
    report["gold_sha256"] = hashlib.sha256((corpus / "gold.json").read_bytes()).hexdigest()
    report["configuration"] = {"database": "sqlite", "retrieval": "bm25", "identity": "synthetic",
                               "worker_transport": "direct"}
    _write_json(output / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "run"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.operation == "generate":
        versions, gold = generate_corpus(args.output)
        print(json.dumps({"suite": SUITE, "pdf_versions": len(versions), "checks": len(gold["questions"])}))
        return
    report = run_benchmark(args.output)
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False))
    mandatory = ("http_status", "scope", "version", "citation_grounding", "file_digest")
    if any(report["metrics"].get(key, {}).get("rate") != 1 for key in mandatory):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
