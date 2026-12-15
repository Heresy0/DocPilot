from scripts.evaluation.payment_holdout import SUITE, run_holdout


def test_frozen_payment_holdout_preserves_scope_versions_and_sources(tmp_path):
    report = run_holdout(tmp_path)

    assert report["suite"] == SUITE
    assert report["gold_sha256"] == "1619d8d81d94f8bfedb9f0ccbcbc4044447b3cf0f74c9a825be736b6e03445c2"
    assert report["manifest_sha256"] == "cf2411ef9a378ffa7803ce2b9a5184a8f08b3c29fc0c88c118101a8233795f92"
    assert (report["archives"], report["pdf_versions"], report["checks"]) == (32, 38, 77)
    assert len({row["id"] for row in report["results"]}) == report["checks"]
    assert sum(category["total"] for category in report["categories"].values()) == report["checks"]
    assert report["categories"]["permission"] == {"passed": 8, "total": 8}
    assert (tmp_path / "report.json").is_file()
    for metric in ("http_status", "scope", "version", "citation_grounding", "file_digest"):
        assert report["metrics"][metric]["rate"] == 1
    for metric in ("gold_quote_recall", "gold_page_recall", "insufficient_evidence"):
        assert 0 < report["metrics"][metric]["passed"] <= report["metrics"][metric]["total"]
