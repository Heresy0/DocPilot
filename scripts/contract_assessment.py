"""Field, retrieval and answer measurements for the mixed corpus. No model judge."""
from collections import defaultdict
from math import ceil
import statistics
import unicodedata


def normalized(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).split()).casefold()


def distribution(values):
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {"n": len(ordered), "mean_ms": round(statistics.mean(ordered), 2),
            **{f"p{q}_ms": round(ordered[ceil(q * len(ordered) / 100) - 1], 2) for q in (50, 95, 99)}}


def edit_distance(a, b):
    last = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(last[j] + 1, row[-1] + 1, last[j-1] + int(x != y)))
        last = row
    return last[-1]


def same_position(actual, wanted):
    if actual.get("page") != wanted["page"]:
        return False
    anchor = actual.get("source_anchor") or {}
    return all(anchor.get(k) == v for k, v in (wanted.get("anchor") or {}).items())


def matches(ref, expected):
    return same_position(ref, expected) and normalized(expected["text"]) in normalized(ref["text"])


def grounded(case, ref):
    page = ref.get("page")
    if not ref.get("chunk_id") or not ref.get("text"):
        return False
    if case["format"] == "scan":
        if ref.get("source_kind") != "pdf_ocr" or page != 1:
            return False
        text = "\n".join(case["cover"] + [b["text"] for b in case["blocks"]])
    elif page == 1 and case["format"] == "pdf":
        text = "\n".join(case["cover"])
    else:
        candidates = [b["text"] for b in case["blocks"] if same_position(ref, b)]
        anchor = ref.get("source_anchor") or {}
        if case["format"] == "docx":
            if ref.get("source_kind") != "docx" or not anchor:
                return False
            if anchor.get("kind") == "paragraph" and 1 <= anchor.get("paragraph", 0) <= len(case["cover"]):
                candidates.append(case["cover"][anchor["paragraph"]-1])
        text = "\n".join(candidates)
    return all(normalized(s) and normalized(s) in normalized(text) for s in ref["text"].split("\n…\n"))


class Scorecard:
    def __init__(self):
        self.values = defaultdict(lambda: [0, 0])
        self.issues = []

    def add(self, key, value, total=1):
        self.values[key][0] += value
        self.values[key][1] += total

    def report(self):
        return {key: {"numerator": round(n, 5), "denominator": d, "ratio": round(n / d, 5) if d else None}
                for key, (n, d) in sorted(self.values.items())}

    def fields(self, case, body):
        expected = dict(case["metadata"], kind=case["kind"], number=case["number"])
        found = body["fields"]
        missed = []
        for key, correct in expected.items():
            choices = found.get(key, [])
            ok = any(candidate["value"] == correct for candidate in choices)
            self.add("field_completeness", int(bool(choices)))
            self.add("field_recall", int(ok))
            self.add(f"field_recall/{key}", int(ok))
            if not ok:
                missed.append(key)
        for key, group in found.items():
            for item in group:
                self.add("field_precision", int(key in expected and item["value"] == expected[key]))
                self.add("field_reference_grounding", int(grounded(case, item["source"])))
        self.add("all_fields_exact", int(not missed and sum(map(len, found.values())) == len(expected)))
        if missed:
            self.issues.append({"id": case["id"], "missing_or_wrong": missed})

    def retrieval(self, case, topic, row, version_id):
        expected = case["gold"][topic]
        right_version = row.get("version_id") == version_id
        quotes = row.get("evidence", [])
        self.add("version_match", int(right_version))
        valid, ranks = [], []
        for quote in quotes:
            ok = right_version and grounded(case, quote)
            relevant = ok and any(matches(quote, s) for s in expected)
            self.add("citation_grounding", int(ok))
            self.add("citation_relevance", int(relevant))
            valid.append(relevant)
        for item in expected:
            ranks.append(next((i for i, ref in enumerate(quotes, 1) if right_version and matches(ref, item)), None))
        if expected:
            # Macro recall across version/topic queries. Missing queries are scored as zeros.
            for k in (1, 3, 4):
                fraction = sum(rank is not None and rank <= k for rank in ranks) / len(expected)
                self.add(f"recall@{k}", fraction)
                if k == 4:
                    self.add(f"recall@4/{topic}", fraction)
                    self.add(f"recall@4/{case['format']}", fraction)
            first = next((i for i, found in enumerate(valid, 1) if found), None)
            self.add("mrr", 1 / first if first else 0)
            self.add("hybrid_on_positive", int(row.get("retrieval_mode") == "hybrid"))
            excerpt = row.get("summary") or {}
            text = normalized(excerpt.get("text", ""))
            answer = (right_version and row.get("status") == "evidence" and any(
                ok and ref["chunk_id"] == excerpt.get("chunk_id") and text in normalized(ref["text"])
                and any(normalized(e["text"]) in text and same_position(ref, e) for e in expected)
                for ok, ref in zip(valid, quotes, strict=True)))
            complete = bool(answer and all(ranks) and all(valid))
            self.add("multiple_clause_recall@4", int(all(ranks)) if len(expected) > 1 else 0, int(len(expected) > 1))
        else:
            answer = complete = right_version and not quotes and row.get("status") == "insufficient_evidence" and not row.get("summary")
            self.add("no_evidence_correct", int(answer))
        self.add("answer_supported", int(answer))
        self.add("answer_and_all_quotes_correct", int(complete))
        self.add(f"answer/{topic}", int(answer))
        if not complete:
            self.issues.append({"id": case["id"], "topic": topic, "ranks": ranks, "answer": bool(answer),
                                "relevant": valid, "status": row.get("status")})
        return bool(complete)

    def ocr(self, case, page):
        gold = normalized("".join(case["cover"] + [b["text"] for b in case["blocks"]]))
        actual = normalized(page)
        errors = edit_distance(gold, actual)
        self.add("ocr_character_error_rate", errors, len(gold))
        self.add("ocr_page_exact", int(gold == actual))
        self.add("ocr_page_nonempty", int(bool(actual)))
        return errors
