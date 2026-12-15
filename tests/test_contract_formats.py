import hashlib
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from docx import Document as WordDocument
from pypdf import PdfWriter
from sqlalchemy import func, select
from test_contract_worker import contract_db, example_parse, queue_version

from backend.app.db.contracts import (
    Contract,
    ContractOutbox,
    ContractStageRun,
    ContractTask,
    ContractVersion,
    select_version_chunks,
)
from backend.app.db.models import User
from backend.app.documents.ingest import parse_contract_docx, parse_contract_pdf
from backend.app.storage import local as storage
from backend.app.storage.local import InvalidContractFile, original_file, store_original
from backend.app.workers.worker import (
    DocumentWorker,
    InvalidOcrReview,
    OcrReviewUnavailable,
    ocr_review_pages,
    retry_task,
    review_ocr_version,
)

PDFS = Path(__file__).parent / "fixtures" / "pdfs"


def _word_file():
    document = WordDocument()
    document.add_heading("终止与违约责任", level=1)
    document.add_paragraph("")
    document.add_paragraph("收到书面通知后 30 日内可以解除。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "违约金"
    table.cell(0, 1).text = "人民币 1,500 元"
    document.add_paragraph("本条款自 2026 年 12 月 1 日起生效。")
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def _queue_docx(contract_db, stored):
    sessions, contract_id, _ = contract_db
    key, digest, length = stored
    with sessions.begin() as session:
        contract = session.get(Contract, contract_id)
        contract.latest_version_no = 1
        version = ContractVersion(
            contract_id=contract.id, tenant_id=contract.tenant_id, knowledge_base_id=contract.knowledge_base_id,
            number=1, filename="条款.docx", file_format="docx", object_key=key, sha256=digest, size_bytes=length,
        )
        session.add(version)
        session.flush()
        task = ContractTask(version_id=version.id)
        session.add(task)
        session.flush()
        session.add(ContractOutbox(task_id=task.id))
        return task.id, version.id


def _mixed_pdf():
    writer = PdfWriter()
    writer.append(PDFS / "structured_policy.pdf", pages=(0, 1))
    writer.append(PDFS / "scanned_notice.pdf", pages=(0, 1))
    writer.append(PDFS / "structured_policy.pdf", pages=(0, 1))
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_docx_original_and_body_locators_are_preserved(contract_db):
    sessions, contract_id, root = contract_db
    payload = _word_file()
    stored = store_original(root, BytesIO(payload), 2_000_000, file_format="docx")
    key, digest, length = stored
    assert (digest, length) == (hashlib.sha256(payload).hexdigest(), len(payload))
    original = original_file(root, key, file_format="docx")
    assert original.read_bytes() == payload
    with pytest.raises(FileNotFoundError):
        original_file(root, key, file_format="pdf")

    documents = parse_contract_docx(original)
    assert [document.page_content for document in documents] == [
        "终止与违约责任", "收到书面通知后 30 日内可以解除。",
        "违约金 | 人民币 1,500 元", "本条款自 2026 年 12 月 1 日起生效。",
    ]
    anchors = [
        {"kind": "paragraph", "paragraph": 1, "section": ["终止与违约责任"]},
        {"kind": "paragraph", "paragraph": 3, "section": ["终止与违约责任"]},
        {"kind": "table_row", "table": 1, "row": 1, "section": ["终止与违约责任"]},
        {"kind": "paragraph", "paragraph": 4, "section": ["终止与违约责任"]},
    ]
    assert [document.metadata["source_anchor"] for document in documents] == anchors

    task_id, version_id = _queue_docx(contract_db, stored)
    assert DocumentWorker(sessions, root).run(task_id) == "succeeded"
    with sessions() as session:
        version = session.get(ContractVersion, version_id)
        assert version.file_format == "docx"
        assert session.get(Contract, contract_id).current_version_id == version_id
        chunks = session.scalars(select_version_chunks(version)).all()
        assert [chunk.source_anchor for chunk in chunks] == anchors
        assert all(chunk.source_kind == "docx" and chunk.page is None for chunk in chunks)


def test_docx_rejects_generic_zip_wrong_format_and_unpacked_limit(tmp_path, monkeypatch):
    asset = BytesIO()
    with ZipFile(asset, "w", compression=ZIP_DEFLATED) as package:
        package.writestr("readme.txt", "普通 ZIP 文件")
    with pytest.raises(InvalidContractFile, match="有效的 DOCX"):
        store_original(tmp_path, BytesIO(asset.getvalue()), 2_000_000, file_format="docx")
    with pytest.raises(InvalidContractFile, match="有效的 PDF"):
        store_original(tmp_path, BytesIO(_word_file()), 2_000_000, file_format="pdf")
    monkeypatch.setattr(storage, "_MAX_DOCX_UNPACKED", 100_000)
    with pytest.raises(InvalidContractFile, match="解压后的内容超过限制"):
        store_original(tmp_path, BytesIO(_word_file()), 2_000_000, file_format="docx")
    assert list(tmp_path.iterdir()) == []


def test_ocr_approval_precedes_vectors_and_retries_keep_old_ready(contract_db):
    sessions, contract_id, root = contract_db
    old_task, old_version = queue_version(contract_db, 1)
    assert DocumentWorker(sessions, root, parser=example_parse).run(old_task) == "succeeded"
    task_id, version_id = queue_version(contract_db, 2, payload=_mixed_pdf())
    recognized = []
    indexed = []

    def ocr(_path, page):
        recognized.append(page)
        return "可以于 2026-12-31 前解除，违约金为 50 元。", 63.2

    def parse(path):
        return parse_contract_pdf(path, ocr_enabled=True, ocr_page=ocr)

    class VectorIndex:
        def index(self, version, chunks):
            indexed.append([(chunk.id, chunk.page, chunk.text, chunk.source_kind) for chunk in chunks])
            if len(indexed) == 1:
                raise TimeoutError
            return "a" * 64

    worker = DocumentWorker(sessions, root, VectorIndex(), parser=parse, retry_delay_seconds=0)
    assert worker.run(task_id) == "awaiting_review"
    assert recognized == [2]
    assert worker.run(task_id) == "skipped"
    assert not indexed
    corrected = "不可以于 2026-12-31 前解除，违约金为 500 元。" + "双方应继续履行合同义务。" * 40
    with sessions.begin() as session:
        task = session.get(ContractTask, task_id)
        version = session.get(ContractVersion, version_id)
        reviewer = User(tenant_id=version.tenant_id, external_subject="reviewer", name="测试复核人")
        session.add(reviewer)
        session.flush()
        assert (version.state, task.status, task.stage) == ("awaiting_review",) * 3
        assert task.lease_token is None and task.lease_until is None
        assert session.get(Contract, contract_id).current_version_id == old_version
        assert not version.field_evidence
        assert ocr_review_pages(session, version) == [
            {"page": 2, "text": "可以于 2026-12-31 前解除，违约金为 50 元。", "confidence": 63.2},
        ]
        assert session.scalar(select(func.count()).select_from(ContractOutbox).where(
            ContractOutbox.task_id == task_id,
        )) == 1
        assert not retry_task(session, task_id)
        with pytest.raises(InvalidOcrReview):
            review_ocr_version(session, version, task, reviewer_id=reviewer.id, page_texts={})
        assert version.state == "awaiting_review"
        review_ocr_version(session, version, task, reviewer_id=reviewer.id, page_texts={2: corrected})
        assert (version.state, task.status, task.stage) == ("pending", "queued", "index")
        assert version.reviewed_by == reviewer.id and version.reviewed_at is not None
        with pytest.raises(OcrReviewUnavailable):
            review_ocr_version(session, version, task, reviewer_id=reviewer.id, page_texts={2: corrected})

    assert worker.run(task_id) == "queued"
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == old_version
    assert worker.run(task_id) == "succeeded"
    assert indexed[0] == indexed[1]
    assert {page for _, page, _, source in indexed[0] if source == "pdf_text"} == {1, 3}
    ocr_texts = [content for _, page, content, source in indexed[0] if source == "pdf_ocr" and page == 2]
    assert len(ocr_texts) > 1 and ocr_texts[0].startswith("不可以于 2026-12-31 前解除，违约金为 500 元。")
    assert all("为 50 元" not in content for content in ocr_texts)
    assert [chunk_id for chunk_id, *_ in indexed[0]] == [
        hashlib.sha256(f"{version_id}:{ordinal}".encode()).hexdigest()
        for ordinal in range(1, len(indexed[0]) + 1)
    ]
    with sessions() as session:
        assert session.get(Contract, contract_id).current_version_id == version_id
        assert session.get(ContractVersion, old_version).state == "ready"
        stages = session.scalars(select(ContractStageRun).where(
            ContractStageRun.task_id == task_id,
        ).order_by(ContractStageRun.attempt)).all()
        assert [(row.stage, row.status) for row in stages] == [
            ("parse", "succeeded"), ("index", "failed"), ("index", "succeeded"),
        ]


def test_empty_scan_cannot_be_published_by_an_empty_review(contract_db):
    sessions, contract_id, root = contract_db
    task_id, version_id = queue_version(contract_db, 1, payload=(PDFS / "scanned_notice.pdf").read_bytes())
    worker = DocumentWorker(
        sessions, root, parser=lambda path: parse_contract_pdf(
            path, ocr_enabled=True, ocr_page=lambda _path, _page: ("", None),
        ),
    )
    assert worker.run(task_id) == "awaiting_review"
    with sessions.begin() as session:
        task = session.get(ContractTask, task_id)
        version = session.get(ContractVersion, version_id)
        assert ocr_review_pages(session, version) == [{"page": 1, "text": "", "confidence": None}]
        with pytest.raises(InvalidOcrReview, match="必须包含可检索的正文"):
            review_ocr_version(session, version, task, reviewer_id=uuid4(), page_texts={1: ""})
        assert session.get(Contract, contract_id).current_version_id is None
