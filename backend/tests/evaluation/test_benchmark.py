from scripts.evaluation.benchmark import run_benchmark


def test_frozen_contract_benchmark_proves_scope_version_and_citations(tmp_path):
    report = run_benchmark(tmp_path)

    assert report["gold_sha256"] == "724812cc72ba893447d43f93a0cbe27f84d3f51cd2107ecc96c6b1d54456b798"
    assert (report["archives"], report["pdf_versions"], report["checks"]) == (52, 58, 45)
    assert (tmp_path / "report.json").is_file()
    for metric in ("http_status", "scope", "version", "citation_grounding", "file_digest"):
        assert report["metrics"][metric]["rate"] == 1
    for metric in ("gold_quote_recall", "gold_page_recall", "insufficient_evidence"):
        assert 0 < report["metrics"][metric]["passed"] <= report["metrics"][metric]["total"]
