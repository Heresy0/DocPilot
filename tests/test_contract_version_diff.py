from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.contracts import version_diff
from backend.app.contracts.models import ContractChunk, ContractVersion
from backend.app.contracts.version_diff import VersionDiffError, compare_versions


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    # Only the actual scoped chunk query is exercised here. Version admission
    # and authorization are covered separately by the route.
    ContractChunk.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _versions():
    scope = {"tenant_id": uuid4(), "knowledge_base_id": uuid4(), "contract_id": uuid4()}
    return tuple(ContractVersion(id=uuid4(), **scope, state="ready", filename=f"v{index}.pdf", file_format="pdf")
                 for index in (1, 2))


def _insert(session, version, pages):
    chunks = [ContractChunk(id=f"{version.id}:{index}", version_id=version.id, tenant_id=version.tenant_id,
                            knowledge_base_id=version.knowledge_base_id, ordinal=index, page=page, text=text)
              for index, (page, text) in enumerate(pages, start=1)]
    session.add_all(reversed(chunks))
    session.flush()
    return chunks


def _reference(chunk, text=None):
    return {"chunk_id": chunk.id, "page": chunk.page, "text": text if text is not None else chunk.text}


def test_changes_use_excerpts_from_the_correct_version_and_page(session):
    old, new = _versions()
    old_parts = _insert(session, old, [
        (1, "总则。原合同需要先登记。"), (2, "其他事项。见票后30日付款。"), (3, "完毕后归档。"),
    ])
    new_parts = _insert(session, new, [
        (1, "总则。其他事项。"), (3, "见票后20日付款。完毕后归档。"), (4, "延期通知须经双方确认。"),
    ])
    result = compare_versions(session, old, new)
    assert (result["old_version_id"], result["new_version_id"]) == (old.id, new.id)
    assert result["counts"] == {"added": 1, "removed": 1, "modified": 1}
    assert result["changes"] == [
        {"kind": "removed", "old": [_reference(old_parts[0], "原合同需要先登记。")], "new": []},
        {"kind": "modified", "old": [_reference(old_parts[1], "见票后30日付款。")],
         "new": [_reference(new_parts[1], "见票后20日付款。")]},
        {"kind": "added", "old": [], "new": [_reference(new_parts[2])]},
    ]


def test_pagination_wrap_and_width_only_changes_compare_equal(session):
    old, new = _versions()
    _insert(session, old, [(1, "付款期为３０\n日。The supplier shall"), (2, "retain records. 自行归档。")])
    _insert(session, new, [(1, "付款期为30日。The supplier   shall retain\nrecords. 自行归"), (2, "档。")])
    assert compare_versions(session, old, new)["changes"] == []


def test_a_modified_sentence_can_reference_multiple_original_pages(session):
    old, new = _versions()
    old_parts = _insert(session, old, [(2, "验收后十"), (3, "日书面通知。")])
    new_parts = _insert(session, new, [(4, "验收后十五日书面通知。")])
    assert compare_versions(session, old, new)["changes"] == [
        {"kind": "modified", "old": [_reference(part) for part in old_parts], "new": [_reference(new_parts[0])]},
    ]


def test_same_page_chunk_overlap_is_merged_but_cross_page_repetition_remains(session):
    old, new = _versions()
    prefix = "双方依法履行本合同约定。" * 13
    overlap = "交割记录由双方书面签认并各自保存。"
    tail = "交付后应先记录设备状态。"
    _insert(session, old, [(1, prefix + overlap), (1, overlap + tail)])
    _insert(session, new, [(1, prefix), (2, overlap + tail)])
    assert compare_versions(session, old, new)["changes"] == []

    repeated, single = _versions()
    _insert(session, repeated, [(1, prefix + overlap), (2, overlap + tail)])
    _insert(session, single, [(1, prefix + overlap), (2, tail)])
    assert compare_versions(session, repeated, single)["counts"]["removed"] == 1


def test_word_boundaries_and_decimal_values_remain_significant(session):
    old, new = _versions()
    _insert(session, old, [(2, "编号 A B。应支付人民币30.50元。")])
    _insert(session, new, [(2, "编号 AB。应支付人民币35.50元。")])
    changes = compare_versions(session, old, new)["changes"]
    assert changes == [{"kind": "modified", "old": [{"chunk_id": f"{old.id}:1", "page": 2,
                                                     "text": "编号 A B。应支付人民币30.50元。"}],
                        "new": [{"chunk_id": f"{new.id}:1", "page": 2, "text": "编号 AB。应支付人民币35.50元。"}]}]


@pytest.mark.parametrize("field, value", [("contract_id", uuid4()), ("tenant_id", uuid4()),
                                          ("knowledge_base_id", uuid4()), ("state", "pending"),
                                          ("file_format", "xls")])
def test_different_scope_nonready_and_unsupported_versions_are_rejected(field, value):
    old, new = _versions()
    setattr(new, field, value)
    with pytest.raises(VersionDiffError):
        compare_versions(None, old, new)


def test_same_version_and_empty_extracted_text_are_rejected(session):
    old, new = _versions()
    with pytest.raises(VersionDiffError, match="不同版本"):
        compare_versions(session, old, old)
    _insert(session, old, [(1, " \n ")])
    _insert(session, new, [(1, "付款日另行约定。")])
    with pytest.raises(VersionDiffError, match="没有可供比较的正文"):
        compare_versions(session, old, new)


def test_alignment_limit_returns_a_clear_error_without_partial_changes(session, monkeypatch):
    old, new = _versions()
    _insert(session, old, [(1, "条款一。条款二。")])
    _insert(session, new, [(1, "条款甲。条款二。")])
    monkeypatch.setattr(version_diff, "_MAX_ALIGNMENT_PAIRS", 3)
    with pytest.raises(VersionDiffError, match="分句过多"):
        compare_versions(session, old, new)


def test_diff_requires_an_anchor_and_review_before_serving_word_or_scan(session):
    old, new = _versions()
    _insert(session, old, [(1, "甲方应在收到发票后30日内支付合同款。")])
    row, = _insert(session, new, [(1, "甲方应在收到发票后45日内支付合同款。")])
    row.source_kind = "pdf_ocr"
    with pytest.raises(VersionDiffError, match="尚未复核"):
        compare_versions(session, old, new)
    new.file_format, row.source_kind, row.page = "docx", "docx", None
    with pytest.raises(VersionDiffError, match="段落或表格"):
        compare_versions(session, old, new)
    row.source_anchor = {"kind": "paragraph", "paragraph": 3}
    change = compare_versions(session, old, new)
    term, = change["term_changes"]
    assert "period" in term["fields"] and term["old"]["period"] == 30 and term["new"]["period"] == 45
    assert change["changes"][0]["new"][0]["source_anchor"]["paragraph"] == 3
