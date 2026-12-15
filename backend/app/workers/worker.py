from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from langchain_core.documents import Document
from sqlalchemy import select, update

from ..analysis.evidence import field_clues
from ..contracts.structured import extract_structured
from ..db.contracts import (
    Contract,
    ContractChunk,
    ContractExtraction,
    ContractOutbox,
    ContractStageRun,
    ContractTask,
    ContractVersion,
    select_version_chunks,
    utcnow,
)
from ..documents.ingest import (
    MAX_OCR_PAGE_CHARACTERS,
    SOURCE_PDF_OCR,
    SOURCE_PDF_TEXT,
    RejectedDocument,
    parse_contract_docx,
    parse_contract_pdf,
    split_contract_text,
)
from ..storage.local import original_file

logger = logging.getLogger(__name__)


class OcrReviewUnavailable(ValueError):
    """The version has no OCR review checkpoint that can be accepted."""


class InvalidOcrReview(ValueError):
    """The review did not provide a valid transcription for each OCR page."""


def _document_chunks(version, documents) -> list[ContractChunk]:
    chunks = []
    for ordinal, document in enumerate(documents, 1):
        text = document.page_content.strip()
        source_kind = document.metadata.get("source_kind", SOURCE_PDF_TEXT)
        if text or source_kind == SOURCE_PDF_OCR:
            chunks.append(ContractChunk(
                id=hashlib.sha256(f"{version.id}:{ordinal}".encode()).hexdigest(),
                version_id=version.id, tenant_id=version.tenant_id,
                knowledge_base_id=version.knowledge_base_id, ordinal=ordinal,
                page=document.metadata.get("page", document.metadata.get("page_start")), text=text,
                source_kind=source_kind, source_anchor=document.metadata.get("source_anchor"),
                ocr_confidence=document.metadata.get("ocr_confidence"),
            ))
    return chunks


def ocr_review_pages(session, version) -> list[dict]:
    if version.state != "awaiting_review":
        raise OcrReviewUnavailable("合同版本没有待复核的 OCR 页面。")
    return [
        {"page": chunk.page, "text": chunk.text, "confidence": chunk.ocr_confidence}
        for chunk in session.scalars(select_version_chunks(version).where(
            ContractChunk.source_kind == SOURCE_PDF_OCR,
        ))
    ]


def review_ocr_version(
    session, version, task, *, reviewer_id: UUID, page_texts: Mapping[int, str],
) -> None:
    # The caller holds the version lock and writes the audit event in this transaction.
    task = session.scalar(
        select(ContractTask).where(
            ContractTask.id == task.id, ContractTask.version_id == version.id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if (task is None or version.state != "awaiting_review"
            or task.status != "awaiting_review" or task.stage != "awaiting_review"):
        raise OcrReviewUnavailable("合同版本没有待复核的 OCR 页面。")
    old_chunks = session.scalars(select_version_chunks(version)).all()
    required = {chunk.page for chunk in old_chunks if chunk.source_kind == SOURCE_PDF_OCR}
    if not required or None in required:
        raise OcrReviewUnavailable("合同版本的 OCR 复核记录不可用。")
    if (set(page_texts) != required or any(type(page) is not int for page in page_texts)
            or any(not isinstance(text, str) or "\0" in text or len(text) > MAX_OCR_PAGE_CHARACTERS
                   for text in page_texts.values())):
        raise InvalidOcrReview("请为每个待复核页提交完整页文本，并确认其中的数字、日期和否定措辞。")

    documents = []
    for chunk in old_chunks:
        source_kind = chunk.source_kind or SOURCE_PDF_TEXT
        parts = split_contract_text(page_texts[chunk.page]) if source_kind == SOURCE_PDF_OCR else [chunk.text]
        documents.extend(
            Document(page_content=part, metadata={
                "page": chunk.page, "source_kind": source_kind,
                "source_anchor": chunk.source_anchor, "ocr_confidence": chunk.ocr_confidence,
            })
            for part in parts
        )
    reviewed = _document_chunks(version, documents)
    if not reviewed:
        raise InvalidOcrReview("复核后的合同必须包含可检索的正文。")

    for chunk in old_chunks:
        session.delete(chunk)
    session.flush()
    session.add_all(reviewed)
    now = utcnow()
    version.field_evidence = field_clues(reviewed)
    version.state = "pending"
    version.reviewed_at, version.reviewed_by = now, reviewer_id
    task.status = "queued"
    task.stage = "index"
    task.available_at = now
    task.attempt_limit = max(task.attempt_limit, task.attempts + 3)
    task.last_error = None
    session.add(ContractOutbox(task_id=task.id, kind="index", available_at=now))


def retry_task(session, task_id: UUID) -> bool:
    """Schedule an authorized, failed task with its original checkpoints."""
    task = session.scalar(
        select(ContractTask).where(ContractTask.id == task_id, ContractTask.status == "failed")
        .with_for_update().execution_options(populate_existing=True)
    )
    if task is None:
        return False
    now = utcnow()
    task.attempt_limit = max(task.attempt_limit, task.attempts + 3)
    task.status = "queued"
    task.available_at = now
    task.last_error = None
    session.get(ContractVersion, task.version_id).state = "pending"
    session.add(ContractOutbox(task_id=task.id, kind="index", available_at=now))
    return True


class DocumentWorker:
    """Execute the durable task directly or after delivery from RabbitMQ."""

    def __init__(
        self, session_factory, storage_root, vector_index=None, *, parser=None,
        lease_seconds=600, retry_delay_seconds=10, role="both", objects=None,
    ):
        if role not in ("both", "parse", "index") or lease_seconds <= 0:
            raise ValueError("文档任务阶段或租约配置错误。")
        self._role = role
        self._objects = objects
        self._sessions = session_factory
        self._storage_root = Path(storage_root).resolve()
        self._vector_index = vector_index
        self._parse = parser
        self._lease = timedelta(seconds=lease_seconds)
        self._retry_delay = retry_delay_seconds

    def _claim(self, task_id):
        now = utcnow()
        token = uuid4()
        with self._sessions.begin() as session:
            row = session.execute(
                update(ContractTask)
                .where(
                    ContractTask.id == task_id,
                    ContractTask.stage.in_(("parse", "index") if self._role == "both" else (self._role,)),
                    ContractTask.status == "queued",
                    ContractTask.available_at <= now,
                )
                .values(
                    status="running", attempts=ContractTask.attempts + 1,
                    lease_until=now + self._lease, lease_token=token,
                )
                .returning(ContractTask.version_id, ContractTask.attempts, ContractTask.stage)
            ).one_or_none()
            if row is not None:
                session.add(ContractStageRun(
                    task_id=task_id, attempt=row.attempts, stage=row.stage,
                    status="running", started_at=now,
                ))
                return row.version_id, row.stage, token
        return None

    def _locked_task(self, session, task_id, token):
        return session.scalar(
            select(ContractTask).where(
                ContractTask.id == task_id, ContractTask.status == "running",
                ContractTask.lease_token == token, ContractTask.lease_until > utcnow(),
            ).with_for_update()
        )

    @staticmethod
    def _close_stage(session, task, status, now):
        session.execute(
            update(ContractStageRun).where(
                ContractStageRun.task_id == task.id, ContractStageRun.attempt == task.attempts,
                ContractStageRun.stage == task.stage, ContractStageRun.status == "running",
            ).values(status=status, finished_at=now)
        )

    def _parse_version(self, version):
        try:
            if self._objects is not None:
                path = self._objects.resolve(version, self._storage_root)
            else:
                path = original_file(self._storage_root, version.object_key, file_format=version.file_format)
        except FileNotFoundError as exc:
            raise RejectedDocument("原件不存在或无法读取。") from exc
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != version.sha256:
            raise RejectedDocument("原件校验失败。")
        parser = self._parse or (parse_contract_docx if version.file_format == "docx" else parse_contract_pdf)
        chunks = _document_chunks(version, parser(path))
        if not chunks:
            raise RejectedDocument("合同未提取到可检索的正文。")
        return chunks

    def _save_parse(self, task_id, token, chunks):
        with self._sessions.begin() as session:
            task = self._locked_task(session, task_id, token)
            if task is None:
                return "skipped"
            now = utcnow()
            session.add_all(chunks)
            version = session.get(ContractVersion, task.version_id)
            self._close_stage(session, task, "succeeded", now)
            if any(chunk.source_kind == SOURCE_PDF_OCR for chunk in chunks):
                version.state = "awaiting_review"
                task.status = task.stage = "awaiting_review"
                task.lease_until = task.lease_token = None
                return "awaiting_review"
            version.field_evidence = field_clues(chunks)
            task.stage = "index"
            if self._role == "parse":
                # The checkpoint, stage transition and notification commit together.
                task.status, task.available_at = "queued", now
                task.lease_until = task.lease_token = None
                task.attempt_limit = max(task.attempt_limit, task.attempts + 3)
                session.add(ContractOutbox(task_id=task.id, kind="index", available_at=now))
                return "handoff"
            task.lease_until = now + self._lease
            session.add(ContractStageRun(
                task_id=task.id, attempt=task.attempts, stage="index",
                status="running", started_at=now,
            ))
            return "index"

    def _load_chunks(self, version):
        with self._sessions() as session:
            return session.scalars(select_version_chunks(version)).all()

    def _publish(self, task_id, token, version, extraction, fingerprint=None):
        with self._sessions.begin() as session:
            task = self._locked_task(session, task_id, token)
            if task is None:
                return False
            now = utcnow()
            self._close_stage(session, task, "succeeded", now)
            session.execute(update(Contract).where(
                Contract.id == version.contract_id,
                Contract.tenant_id == version.tenant_id,
                Contract.knowledge_base_id == version.knowledge_base_id,
                Contract.current_version_no < version.number,
            ).values(current_version_id=version.id, current_version_no=version.number))
            session.execute(update(ContractVersion).where(
                ContractVersion.id == version.id,
                ContractVersion.tenant_id == version.tenant_id,
            ).values(state="ready", vector_index_fingerprint=fingerprint,
                     vector_indexed_at=now if fingerprint else None))
            if session.get(ContractExtraction, version.id) is None:
                session.add(ContractExtraction(version_id=version.id, data=extraction))
            task.status = "succeeded"
            task.stage = "ready"
            task.last_error = None
            task.lease_until = task.lease_token = None
            return True

    def _record_failure(self, session, task, *, retryable, message, now):
        self._close_stage(session, task, "failed", now)
        task.last_error = message
        task.lease_until = task.lease_token = None
        if retryable and task.attempts < task.attempt_limit:
            task.status = "queued"
            delay = min(300, self._retry_delay * 2 ** min(task.attempts - 1, 5))
            task.available_at = now + timedelta(seconds=delay)
            session.add(ContractOutbox(task_id=task.id, kind="index", available_at=task.available_at))
        else:
            task.status = "failed"
            session.get(ContractVersion, task.version_id).state = "failed"
            session.add(ContractOutbox(task_id=task.id, kind="failed", available_at=now))
        return task.status

    def recover_expired(self) -> int:
        now = utcnow()
        with self._sessions.begin() as session:
            expired = session.scalars(select(ContractTask).where(
                ContractTask.status == "running", ContractTask.lease_until <= now,
            ).order_by(ContractTask.lease_until).limit(50).with_for_update(skip_locked=True)).all()
            for task in expired:
                self._record_failure(
                    session, task, retryable=True, message="Worker 租约过期，可恢复任务。", now=now,
                )
            return len(expired)

    def run(self, task_id: UUID) -> str:
        claim = self._claim(task_id)
        if claim is None:
            with self._sessions.begin() as session:
                task = session.get(ContractTask, task_id, with_for_update=True)
                if task is not None and task.status == "queued":
                    if self._role != "both" and task.stage != self._role:
                        # A pre-cutover delivery or delayed duplicate reached the old queue.
                        pending = session.scalar(select(ContractOutbox.id).where(
                            ContractOutbox.task_id == task_id, ContractOutbox.published_at.is_(None),
                        ).limit(1))
                        if pending is None:
                            session.add(ContractOutbox(task_id=task.id, kind="index", available_at=task.available_at))
                        return "rerouted"
                    return "deferred"
            return "skipped"
        version_id, stage, token = claim
        try:
            with self._sessions() as session:
                version = session.get(ContractVersion, version_id)
            if stage == "parse":
                outcome = self._save_parse(task_id, token, self._parse_version(version))
                if outcome != "index":
                    return outcome
            chunks = self._load_chunks(version)
            if not chunks:
                raise RejectedDocument("解析检查点没有可检索的分块。")
            if version.reviewed_at is None and any(chunk.source_kind == SOURCE_PDF_OCR for chunk in chunks):
                raise RejectedDocument("OCR 页面必须完成复核后才能发布。")
            extraction = extract_structured(chunks)
            fingerprint = self._vector_index.index(version, chunks) if self._vector_index is not None else None
            return "succeeded" if self._publish(task_id, token, version, extraction, fingerprint) else "skipped"
        except Exception as error:  # noqa: BLE001 - 任务边界统一处理拒绝、重试和失败记录。
            permanent = isinstance(error, RejectedDocument)
            message = str(error) if permanent else "处理失败，请查看任务日志或稍后重试。"
            logger.warning("contract_task_failure task_id=%s error_type=%s", task_id, type(error).__name__)
            with self._sessions.begin() as session:
                task = self._locked_task(session, task_id, token)
                if task is None:
                    return "skipped"
                return self._record_failure(session, task, retryable=not permanent, message=message, now=utcnow())
