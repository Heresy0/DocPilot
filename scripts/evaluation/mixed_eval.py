"""Run a frozen mixed-format assessment inside a newly bootstrapped isolated stack."""
import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import requests

from scripts.evaluation.assessment import Scorecard, distribution, grounded, matches, normalized
from scripts.evaluation.mixed_corpus import BUYERS, GOLD, QUESTIONS, TOPICS, VERSION, cases


def expect(value, desc):
    if not value:
        raise RuntimeError(desc)


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8", newline="\n")


def cache_metrics(raw):
    return {f"{k}/{status}": int(float(n)) for k, status, n in re.findall(
        r'contract_cache_requests_total\{kind="([a-z]+)",outcome="([a-z_]+)"\} ([\d.e+]+)', raw)}


class Assessment:
    def __init__(self, output, session, api, refresh):
        self.output, self.client, self.api, self.refresh = Path(output), session, api, refresh
        expect(re.fullmatch(r"http://127\.0\.0\.1:\d+/api", api) and api.split(":")[-1].split("/")[0] not in
               {"8000", "8001", "8012"}, "The evaluation must use an isolated loopback API.")
        self.corpus = self.output / "corpus"
        self.manifest = json.loads((self.corpus / "manifest.json").read_text("utf8"))
        expect(hashlib.sha256((self.corpus / "gold.json").read_bytes()).hexdigest() == GOLD, "Invalid gold")
        self.samples = list(cases())
        self.current = [sample for sample in self.samples if sample["current"]]
        self.records, self.versions, self.tasks = {}, {}, {}
        self.scores, self.times, self.formats = Scorecard(), defaultdict(list), Counter()
        self.origins, self.current_ids = {}, {}
        self.generated, self.ocr_pages = [], []
        self.ready = set()
        self.last_login = time.monotonic()
        self.report = {"corpus": VERSION, "gold_sha256": GOLD}
        self.events = self.output / "results.jsonl"
        expect(not self.events.exists(), "Use a fresh evaluation directory.")

    def record(self, kind, **details):
        with self.events.open("a", encoding="utf-8", newline="\n") as file:
            print(json.dumps({"event": kind, **details}, ensure_ascii=False, default=str), file=file)

    def renew(self, force=False):
        if force or time.monotonic() - self.last_login > 145:
            self.refresh()
            self.last_login = time.monotonic()

    def request(self, path, *, method="GET", expected=200, timer=None, **kwargs):
        self.renew()
        start = time.monotonic()
        r = self.client.request(method, self.api + path, timeout=(4, 72), allow_redirects=False, **kwargs)
        if timer:
            self.times[timer].append(1000 * (time.monotonic() - start))
        if r.status_code not in (expected if isinstance(expected, tuple) else (expected,)):
            self.record("unexpected_http", path=path, expected=expected, status=r.status_code, message=r.text[:280])
        expect(r.status_code in (expected if isinstance(expected, tuple) else (expected,)),
               f"Expected {expected}, received {r.status_code} on {path}")
        return r

    def post(self, path, body, **kwargs):
        return self.request(path, method="POST", json=body, **kwargs).json()

    def source(self, sample):
        item = self.manifest[sample["id"]]
        data = (self.corpus / item["filename"]).read_bytes()
        expect(hashlib.sha256(data).hexdigest() == item["sha256"], "Changed synthetic original")
        return item["filename"], data

    def send(self, sample):
        code = sample["number"]
        if code not in self.records:
            data = self.post("/contracts", {"number": code, "title": sample["title"] + " " + code,
                                           "kind": sample["kind"], "library_id": self.library}, expected=201)
            self.records[code] = data["id"]
        name, content = self.source(sample)
        started = time.monotonic()
        path = "/contracts/" + self.records[code] + "/versions"
        original = self.request(path, method="POST", expected=202, files={"file": (name, content)},
                                data={"fields": json.dumps(sample["metadata"])}, timer="upload").json()
        vid, job = original["id"], original["task"]["id"]
        self.versions[sample["id"]] = vid
        self.origins[vid] = sample
        self.tasks[sample["id"]] = job
        if sample["current"]:
            self.current_ids[code] = vid
        return started, path + "/" + vid, job

    def await_result(self, sample, started, path, job):
        reviewed = False
        while time.monotonic() - started < 240:
            r = self.request("/contract-tasks/" + job).json()
            if r["status"] in ("succeeded", "failed"):
                success = r["status"] == "succeeded"
                self.scores.add("published", int(success))
                self.scores.add("published/" + sample["format"], int(success))
                self.scores.add("task_failure", int(not success))
                self.record("task", id=sample["id"], attempts=r["attempts"], status=r["status"],
                            elapsed_ms=round((time.monotonic() - started) * 1000, 2))
                if success:
                    self.times["upload_to_ready"].append((time.monotonic() - started) * 1000)
                    self.ready.add(sample["id"])
                elif sample["format"] == "scan":
                    self.scores.add("ocr_page_nonempty", 0)
                return
            if r["status"] == "awaiting_review" and not reviewed:
                expect(sample["format"] == "scan", "Unexpected OCR page")
                pages = self.request(path + "/ocr-review").json()["pages"]
                expect(len(pages) == 1 and pages[0]["page"] == 1, "Unexpected OCR page count")
                page = pages[0]
                errors = self.scores.ocr(sample, page["text"])
                self.ocr_pages.append({"id": sample["id"], "raw_text": page["text"], "errors": errors,
                                       "confidence": page.get("confidence")})
                # Simulate review using the known source, strictly after recording the raw OCR.
                transcript = "\n".join(sample["cover"] + [item["text"] for item in sample["blocks"]])
                self.post(path + "/ocr-review", {"pages": [{"page": 1, "text": transcript}]}, expected=202)
                reviewed = True
            time.sleep(0.35)
        raise RuntimeError(f"Publication timeout for {sample['id']}")

    def ingest(self):
        expect(self.request("/contracts").json()["total"] == 0, "Refusing a non-empty workspace")
        self.library = next(l["id"] for l in self.request("/contract-libraries").json() if l["permission"] == "admin")
        start = time.monotonic()
        for start_at in range(0, len(self.samples), 8):
            group = self.samples[start_at:start_at+8]
            submitted = [(sample, self.send(sample)) for sample in group]
            for sample, args in submitted:
                self.await_result(sample, *args)
                self.formats[sample["format"]] += 1
            print("Published", len(self.ready), "of", start_at+len(group), flush=True)
        total = time.monotonic() - start
        self.report["ingest"] = {"documents": len(self.records), "formats_by_version": dict(self.formats),
                                 "seconds": round(total, 2), "ready_per_second": round(len(self.ready)/total, 3)}
        save(self.output / "mapping.json", {"records": self.records, "versions": self.versions, "tasks": self.tasks})
        save(self.output / "ocr_before_review.json", self.ocr_pages)
        self.save()
        expect(len(self.ready) == len(self.samples), "Incomplete publication. Report kept; no partial quality run.")
        # Invalid submissions and a replay should leave the business inventory unchanged.
        sample = self.current[0]
        path = "/contracts/" + self.records[sample["number"]] + "/versions"
        for name, data in (("bad.pdf", b"not a pdf"), ("bad.docx", b"PK\x03\x04abc"), ("not-supported.doc", b"abc")):
            self.request(path, method="POST", expected=422, files={"file": (name, data)})
            self.scores.add("invalid_upload_rejected", 1)
        replay = self.request(path, method="POST", expected=202, files={"file": self.source(sample)}).json()
        self.scores.add("replay_same_task", int(replay["task"]["id"] == self.tasks[sample["id"]]))

    def version_path(self, sample):
        return "/contracts/" + self.records[sample["number"]] + "/versions/" + self.versions[sample["id"]]

    def verify_fields(self):
        for sample in self.samples:
            path = self.version_path(sample)
            original = self.request(path + "/file").content
            self.scores.add("original_verified", int(original == self.source(sample)[1]))
            body = self.request(path + "/structured").json()
            self.scores.fields(sample, body)
            self.record("fields", id=sample["id"], fields=body["fields"])
        self.save()

    def verify_queries(self):
        for index, sample in enumerate(self.samples):
            if not index % 8:
                print("Assessing versions", index+1, "to", index+8, flush=True)
            for topic in TOPICS:
                payload = {"question": QUESTIONS[topic][sample["query_set"]], "contract_ids": [self.records[sample["number"]]]}
                if not sample["current"]:
                    payload["version_id"] = self.versions[sample["id"]]
                r = self.request("/contracts/compare", method="POST", json=payload, timer="retrieval", expected=(200, 422))
                body = r.json()
                if r.status_code != 200:
                    self.scores.add("retrieval_request_accepted", 0)
                    row = {}
                else:
                    self.scores.add("retrieval_request_accepted", 1)
                    row = body["rows"][0] if len(body["rows"]) == 1 and body["scope"].get("topic") == topic else {}
                self.scores.retrieval(sample, topic, row, self.versions[sample["id"]])
                self.record("retrieve", id=sample["id"], topic=topic, request=payload, result=body)
        self.save()

    def portfolios(self):
        for company in BUYERS:
            group = [s for s in self.current if s["company"] == company]
            q = f"统计{company}的所有合同总金额，比较付款期限与违约责任"
            body = self.post("/contracts/analyze", {"question": q}, timer="company_analysis")
            self.record("company", company=company, result=body)
            result = body["analysis"]
            found = {row["version_id"] for row in body["rows"]}
            expected = {self.versions[s["id"]] for s in group}
            money = defaultdict(Decimal)
            for s in group:
                money[s["metadata"]["currency"]] += Decimal(s["metadata"]["amount"])
            actual = {g["currency"]: Decimal(g["amount"]) for g in result["totals"]["groups"]}
            self.scores.add("company_scope", int(found == expected and body["count"] == len(group)))
            self.scores.add("company_totals", int(actual == money))
            for s in group:
                for topic in ("payment", "breach"):
                    hits = [c for c in result["citations"] if c["version_id"] == self.versions[s["id"]] and c["topic"] == topic]
                    gold = s["gold"][topic]
                    ok = all(any(matches(hit, e) for hit in hits) for e in gold) and all(
                        grounded(s, hit) and any(matches(hit, e) for e in gold) for hit in hits)
                    self.scores.add("company_complete_topic", int(ok and self.versions[s["id"]] in found))
        self.save()

    def metrics(self):
        data = self.client.get(self.api[:-4] + "/metrics", timeout=12)
        data.raise_for_status()
        return cache_metrics(data.text)

    def speed(self):
        self.renew(force=True)
        before = self.metrics()
        payloads = []
        for n, sample in enumerate(self.current):
            payload = {"question": f"请分别比较付款条件和违约责任，核对案号{sample['number']}",
                       "contract_ids": [self.records[sample["number"]]]}
            payloads.append(payload)
            initial = self.post("/contracts/compare", payload, timer="first_query")
            cached = self.post("/contracts/compare", payload, timer="repeat_query")
            self.scores.add("cache_same_rows", int(initial["rows"] == cached["rows"] and initial["trace_id"] != cached["trace_id"]))
        after = self.metrics()
        self.report["cache_delta"] = {k: v - before.get(k, 0) for k, v in after.items()}
        self.renew(force=True)
        headers = {"Authorization": self.client.headers["Authorization"]}

        def read(index):
            start = time.monotonic()
            payload = payloads[index % len(payloads)]
            try:
                with requests.Session() as client:
                    client.trust_env = False
                    r = client.post(self.api + "/contracts/compare", json=payload, headers=headers,
                                    timeout=30, allow_redirects=False)
                    ok = r.status_code == 200 and r.json()["rows"][0]["contract_id"] == payload["contract_ids"][0]
            except (requests.RequestException, IndexError, KeyError, ValueError):
                ok = False
            return ok, (time.monotonic() - start) * 1000

        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(read, range(128)))
        elapsed = time.monotonic() - start
        self.times["concurrent_success"] = [t for ok, t in outcomes if ok]
        self.report["parallel_queries"] = {"concurrency": 4, "requests": len(outcomes),
                                           "successful": sum(ok for ok, _ in outcomes),
                                           "elapsed_seconds": round(elapsed, 3),
                                           "success_per_second": round(sum(ok for ok, _ in outcomes)/elapsed, 3)}
        self.save()

    def generation(self):
        # Twelve preassigned pairs. Evaluate accepted comparisons independently of fallback.
        self.renew(force=True)
        for n in range(12):
            samples = [self.current[8 * (n % 8) + 1], self.current[8 * (n % 8) + 4]]
            topic = ("payment", "renewal", "termination", "breach")[n // 3]
            payload = {"question": QUESTIONS[topic][n % 3], "generate": True,
                       "contract_ids": [self.records[s["number"]] for s in samples]}
            data = self.post("/contracts/analyze", payload, timer="model_analysis", expected=(200, 422))
            report = data.get("analysis", {"model":"unsupported", "lines":[], "citations":[]})
            indexed = {c["citation"]: c for c in report["citations"]}
            covered = set()
            for line in report["lines"]:
                cite = indexed[line["citation"]]
                sample = self.origins[cite["version_id"]]
                ok = (sample in samples and cite["topic"] == topic and grounded(sample, cite)
                      and normalized(line["sentence"]) in normalized(cite["text"])
                      and any(normalized(line["sentence"]) in normalized(e["text"]) and matches(cite, e)
                              for e in sample["gold"][topic]))
                self.scores.add("generated_line_supported", int(ok))
                if ok:
                    covered.add(cite["version_id"])
            accepted = report["model"] == "verified"
            self.scores.add("model_accepted", int(accepted))
            self.scores.add("model_both_contracts_supported", int(accepted and len(covered) == 2))
            self.generated.append({"id": n+1, "topic": topic, "status": report["model"], "covered": len(covered)})
            self.record("generation", number=n+1, request=payload, result=data)
            print("Model pair", n+1, report["model"], len(covered), flush=True)
        self.report["model_pairs"] = self.generated
        self.save()

    def save(self):
        self.report["measures"] = self.scores.report()
        self.report["latency"] = {k: distribution(v) for k, v in self.times.items()}
        self.report["issues"] = len(self.scores.issues)
        save(self.output / "issues.json", self.scores.issues)
        save(self.output / "measurement.json", self.report)
