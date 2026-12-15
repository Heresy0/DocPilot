"""Score the frozen extraction corpus using only the version's source text."""

import argparse
import hashlib
import json
from pathlib import Path

from backend.app.contracts.structured import EXTRACTION_VERSION, extract_structured
from backend.app.db.contracts import ContractChunk

FIXTURES = Path(__file__).resolve().parents[2] / "backend" / "tests" / "fixtures" / "contract_field_checks.json"
GOLD = "23bb509fe6dfa2f9bc5707c503d5630d75b59fc9c0461086196e67c2e6f57441"


def evaluate():
    source = FIXTURES.read_text("utf-8")
    if hashlib.sha256(source.encode()).hexdigest() != GOLD:
        raise ValueError("Extraction fixtures differ from the published version")
    samples = json.loads(source)
    rows = []
    accuracy = {}

    def score(metric, passed):
        result = accuracy.setdefault(metric, {"passed": 0, "total": 0})
        result["total"] += 1
        result["passed"] += int(passed)
        return passed

    for i, sample in enumerate(samples, 1):
        key = f"sample-{i}"
        text = sample["text"]
        result = extract_structured([ContractChunk(id=key, text=text, page=2, source_kind="pdf_text")])
        clauses, fields = result["clauses"], result["fields"]
        problems = []
        for item in [*clauses, *(x for group in fields.values() for x in group)]:
            ref = item["source"]
            if not score("citations", ref["page"] == 2 and ref["chunk_id"] == key and ref["text"] in text):
                problems.append("citation")
        if "fields" in sample:
            expected = sample["fields"]
            for field, value in expected.items():
                correct = any(item["value"] == value for item in fields.get(field, []))
                score("field_coverage", field in fields)
                if not score("field_recall", correct):
                    problems.append(field)
            for field, group in fields.items():
                for candidate in group:
                    if not score("field_precision", expected.get(field) == candidate["value"]):
                        problems.append("unexpected_" + field)
        if "clause" in sample:
            expected = sample["clause"]
            matches = [c for c in clauses if c["topic"] == expected["topic"]]
            score("topic_recall", bool(matches))
            if not score("clause_exact", any(all(c.get(k) == v for k, v in expected.items()) for c in matches)):
                problems.extend(k for k, v in expected.items() if not matches or matches[0].get(k) != v)
            if len(clauses) > len(matches):
                problems.append("extra_topic")
        if sample.get("empty") and not score("no_false_clause", not clauses):
            problems.append("unexpected_clause")
        rows.append({"id": key, "issues": problems})
    return {"fixture_sha256": GOLD, "version": EXTRACTION_VERSION, "checks": len(rows),
            "clean_checks": sum(not item["issues"] for item in rows), "metrics": accuracy, "results": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(report["metrics"])
    print([x for x in report["results"] if x["issues"]])
