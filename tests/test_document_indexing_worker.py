from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from os import utime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.db.base import Base
from backend.app.db.models import (
    DocumentIndexingJob,
    KnowledgeBase,
    KnowledgeDocument,
    Tenant,
    User,
)
from backend.app.indexing.document_indexing_job_service import (
    DocumentIndexingJobService,
)
from backend.app.indexing.document_indexing_worker import (
    DocumentIndexingWorker,
)
from backend.app.documents.document_upload_service import (
    DocumentUploadResult,
    DocumentUploadService,
)
from backend.app.knowledge.rag import calculate_source_id
from backend.app.monitoring.metrics import REGISTRY
from backend.app.security.retrieval_scope import RetrievalScope


@dataclass(frozen=True, slots=True)
class Scenario:
    scope: RetrievalScope
    user_id: UUID
    storage_dir: Path


class FakeCandidateIndexingService:
    def __init__(
        self,
        session: Session,
        *,
        errors: list[Exception] | None = None,
    ) -> None:
        self._session = session
        self._errors = list(errors or [])
        self.calls: list[Path] = []
        self.manufacturing_review_requirements: list[bool] = []

    def index_document_candidate(
        self,
        *,
        file_path: str | Path,
        scope: RetrievalScope,
        document_id: UUID,
        created_by_user_id: UUID,
        target_version: int,
        candidate_file_name: str,
        candidate_mime_type: str,
        candidate_content_hash: str,
        final_storage_uri: str,
        manufacturing_review_required: bool = False,
    ) -> int:
        path = Path(file_path).resolve()
        self.calls.append(path)
        self.manufacturing_review_requirements.append(manufacturing_review_required)

        if self._errors:
            raise self._errors.pop(0)

        document = self._session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id
                == scope.tenant_id,
                KnowledgeDocument.knowledge_base_id
                == scope.knowledge_base_id,
                KnowledgeDocument.id == document_id,
            )
        )
        assert document is not None
        document.created_by_user_id = created_by_user_id
        document.file_name = candidate_file_name
        document.mime_type = candidate_mime_type
        document.content_hash = candidate_content_hash
        document.storage_uri = final_storage_uri
        document.version = target_version
        document.status = "ready"
        document.last_error = None
        document.metadata_json = {
            "chunk_count": 2,
            "chunking_version": "test-v1",
            "embedding_model": "test-embedding",
        }
        self._session.commit()
        return 2


@pytest.fixture
def session() -> Iterator[Session]:
    engine: Engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={
            "check_same_thread": False,
        },
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(
        dbapi_connection,
        _connection_record,
    ) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    Base.metadata.create_all(engine)

    with Session(engine) as database_session:
        yield database_session

    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def scenario(
    session: Session,
    tmp_path: Path,
) -> Scenario:
    tenant_id = uuid4()
    user_id = uuid4()
    knowledge_base_id = uuid4()
    session.add(
        Tenant(
            id=tenant_id,
            name="Worker 测试企业",
        )
    )
    session.flush()
    session.add_all([
        User(
            id=user_id,
            tenant_id=tenant_id,
            external_subject="worker-user",
            name="Worker User",
        ),
        KnowledgeBase(
            id=knowledge_base_id,
            tenant_id=tenant_id,
            name="技术部知识库",
            visibility="restricted",
        ),
    ])
    session.commit()

    return Scenario(
        scope=RetrievalScope(
            tenant_id=tenant_id,
            knowledge_base_id=knowledge_base_id,
        ),
        user_id=user_id,
        storage_dir=tmp_path / "documents",
    )


@pytest.fixture
def other_scenario(session: Session, scenario: Scenario) -> Scenario:
    scope = RetrievalScope(scenario.scope.tenant_id, uuid4())
    session.add(KnowledgeBase(
        id=scope.knowledge_base_id,
        tenant_id=scope.tenant_id,
        name="另一个知识库",
        visibility="restricted",
    ))
    session.commit()
    return replace(scenario, scope=scope)


def _settings(scenario: Scenario) -> SimpleNamespace:
    return SimpleNamespace(
        document_storage_dir=scenario.storage_dir,
        indexing_job_retry_delay_seconds=0,
        indexing_job_stale_after_seconds=60,
        indexing_failed_file_retention_hours=24,
    )


def _upload(
    session: Session,
    scenario: Scenario,
    *,
    file_name: str,
    content: bytes,
    manufacturing_review_required: bool = False,
) -> DocumentUploadResult:
    return DocumentUploadService(
        session=session,
        storage_dir=scenario.storage_dir,
        max_upload_bytes=1024,
    ).upload(
        file_name=file_name,
        source=BytesIO(content),
        scope=scenario.scope,
        created_by_user_id=scenario.user_id,
        manufacturing_review_required=manufacturing_review_required,
    )


def _target_path(
    scenario: Scenario,
    file_name: str,
) -> Path:
    return (
        scenario.storage_dir
        / str(scenario.scope.tenant_id)
        / str(scenario.scope.knowledge_base_id)
        / file_name
    ).resolve()


def _staged_files(scenario: Scenario) -> list[Path]:
    return list(
        scenario.storage_dir.glob(
            "*/*/.staging/*"
        )
    )


def _add_ready_document(
    session: Session,
    scenario: Scenario,
    *,
    file_name: str,
    content: bytes,
) -> KnowledgeDocument:
    target_path = _target_path(scenario, file_name)
    target_path.parent.mkdir(parents=True)
    target_path.write_bytes(content)
    document = KnowledgeDocument(
        tenant_id=scenario.scope.tenant_id,
        knowledge_base_id=(
            scenario.scope.knowledge_base_id
        ),
        created_by_user_id=scenario.user_id,
        source_id=calculate_source_id(target_path),
        file_name=file_name,
        storage_uri=target_path.as_uri(),
        mime_type="text/plain",
        content_hash=sha256(content).hexdigest(),
        file_size_bytes=len(content),
        status="ready",
        version=1,
        metadata_json={"chunk_count": 1},
    )
    session.add(document)
    session.commit()
    return document


def test_empty_ocr_is_a_permanent_failure_without_automatic_retries(session, scenario):
    from backend.app.documents.pdf_splitter import PdfTextExtractionError
    upload = _upload(session, scenario, file_name="待识别.txt", content=b"scan-placeholder")
    worker = DocumentIndexingWorker(session=session, settings=_settings(scenario),
        indexing_service=FakeCandidateIndexingService(session, errors=[PdfTextExtractionError([2])]))
    assert worker.run_once()
    session.expire_all()
    job = session.get(DocumentIndexingJob, upload.indexing_job.id)
    assert (job.status, job.attempt_count) == ("failed", 1)
    assert session.get(KnowledgeDocument, upload.document.id).status == "failed"
    assert not worker.run_once()


@pytest.mark.parametrize("manufacturing_review_required", [False, True])
def test_worker_completes_new_document(
    session: Session,
    scenario: Scenario,
    manufacturing_review_required: bool,
) -> None:
    upload = _upload(
        session,
        scenario,
        file_name="研发规范.txt",
        content=b"new-document",
        manufacturing_review_required=manufacturing_review_required,
    )
    fake_indexing = FakeCandidateIndexingService(session)
    worker = DocumentIndexingWorker(
        session=session,
        settings=_settings(scenario),
        indexing_service=fake_indexing,
    )

    metric_labels = {"outcome": "completed"}
    metric_before = (
        REGISTRY.get_sample_value(
            "enterprise_indexing_jobs_total",
            metric_labels,
        )
        or 0
    )
    processed = worker.run_once()

    session.expire_all()
    document = session.get(
        KnowledgeDocument,
        upload.document.id,
    )
    job = session.get(
        DocumentIndexingJob,
        upload.indexing_job.id,
    )
    target_path = _target_path(
        scenario,
        "研发规范.txt",
    )

    assert processed is True
    assert REGISTRY.get_sample_value(
        "enterprise_indexing_jobs_total",
        metric_labels,
    ) == metric_before + 1
    assert document is not None
    assert document.status == "ready"
    assert document.version == 1
    assert document.file_size_bytes == len(
        b"new-document"
    )
    assert document.metadata_json["chunk_count"] == 2
    assert job is not None
    assert job.status == "succeeded"
    assert job.attempt_count == 1
    assert job.indexed_chunk_count == 2
    assert job.reservation_released_at is not None
    assert target_path.read_bytes() == b"new-document"
    assert fake_indexing.calls == [target_path]
    assert fake_indexing.manufacturing_review_requirements == [manufacturing_review_required]
    assert _staged_files(scenario) == []
    assert worker.run_once() is False


def test_scoped_worker_uses_mounted_originals_and_leaves_other_jobs_untouched(
    session: Session,
    scenario: Scenario,
    other_scenario: Scenario,
    tmp_path: Path,
) -> None:
    outside = _upload(session, other_scenario, file_name="other.txt", content=b"outside")
    inside = _upload(session, scenario, file_name="owned.txt", content=b"inside")
    original_uri = inside.document.storage_uri
    old = datetime.now(timezone.utc) - timedelta(hours=48)
    outside.indexing_job.available_at = old
    session.commit()

    settings = _settings(scenario)
    settings.source_document_storage_dir = scenario.storage_dir
    settings.document_storage_dir = scenario.storage_dir.rename(tmp_path / "worker files")
    mounted = replace(scenario, storage_dir=settings.document_storage_dir)
    mounted_other = replace(other_scenario, storage_dir=settings.document_storage_dir)
    target = _target_path(mounted, "owned.txt")
    indexing = FakeCandidateIndexingService(session)
    worker = DocumentIndexingWorker(
        session=session,
        settings=settings,
        indexing_service=indexing,
        scopes=frozenset({(scenario.scope.tenant_id, scenario.scope.knowledge_base_id)}),
    )

    staging = target.parent / ".staging"
    other_staging = _target_path(mounted_other, "other.txt").parent / ".staging"
    inside_candidate = next(staging.iterdir())
    orphan = staging / f"{uuid4().hex}.txt"
    other_orphan = other_staging / f"{uuid4().hex}.txt"
    for path in (orphan, other_orphan):
        path.write_bytes(b"orphan")
    for path in (inside_candidate, orphan, other_orphan):
        utime(path, (old.timestamp(), old.timestamp()))

    assert worker.cleanup_orphan_files() == 1
    assert not orphan.exists()
    assert inside_candidate.exists() and other_orphan.exists()

    assert worker.run_once() is True
    assert worker.run_once() is False
    assert indexing.calls == [target]
    assert target.read_bytes() == b"inside"
    assert inside.document.storage_uri == original_uri
    assert inside.indexing_job.status == "succeeded"
    assert outside.indexing_job.status == "queued"
    assert not scenario.storage_dir.exists()


def test_scoped_worker_recovers_and_cleans_failed_candidates_only_in_its_scope(
    session: Session,
    scenario: Scenario,
    other_scenario: Scenario,
) -> None:
    inside = _upload(session, scenario, file_name="owned.txt", content=b"inside").indexing_job
    outside = _upload(session, other_scenario, file_name="other.txt", content=b"outside").indexing_job
    old = datetime.now(timezone.utc) - timedelta(hours=48)
    for job in (inside, outside):
        job.status = "running"
        job.started_at = old
    session.commit()
    worker = DocumentIndexingWorker(
        session=session,
        settings=_settings(scenario),
        indexing_service=FakeCandidateIndexingService(session),
        scopes=frozenset({(scenario.scope.tenant_id, scenario.scope.knowledge_base_id)}),
    )

    assert worker.recover_stale_jobs() == 1
    assert inside.status == "queued"
    assert outside.status == "running"

    for job in (inside, outside):
        job.status = "failed"
        job.finished_at = old
    session.commit()
    assert worker.cleanup_expired_failed_candidates() == 1
    assert inside.staged_candidate_deleted_at is not None
    assert outside.staged_candidate_deleted_at is None
    assert not list(_target_path(scenario, "owned.txt").parent.glob(".staging/*"))
    assert list(_target_path(other_scenario, "other.txt").parent.glob(".staging/*"))


def test_worker_restores_ready_version_and_stops_after_limit(
    session: Session,
    scenario: Scenario,
) -> None:
    document = _add_ready_document(
        session,
        scenario,
        file_name="生产手册.txt",
        content=b"old-version",
    )
    upload = _upload(
        session,
        scenario,
        file_name="生产手册.txt",
        content=b"new-version",
    )
    upload.indexing_job.max_attempts = 2
    session.commit()
    fake_indexing = FakeCandidateIndexingService(
        session,
        errors=[
            RuntimeError("embedding unavailable"),
            RuntimeError("embedding unavailable"),
        ],
    )
    worker = DocumentIndexingWorker(
        session=session,
        settings=_settings(scenario),
        indexing_service=fake_indexing,
    )

    retry_labels = {"outcome": "retry_scheduled"}
    failed_labels = {"outcome": "failed"}
    retry_before = (
        REGISTRY.get_sample_value(
            "enterprise_indexing_jobs_total",
            retry_labels,
        )
        or 0
    )
    failed_before = (
        REGISTRY.get_sample_value(
            "enterprise_indexing_jobs_total",
            failed_labels,
        )
        or 0
    )

    assert worker.run_once() is True
    assert REGISTRY.get_sample_value(
        "enterprise_indexing_jobs_total",
        retry_labels,
    ) == retry_before + 1
    session.expire_all()
    first_attempt = session.get(
        DocumentIndexingJob,
        upload.indexing_job.id,
    )
    assert first_attempt is not None
    assert first_attempt.status == "queued"
    assert _target_path(
        scenario,
        "生产手册.txt",
    ).read_bytes() == b"old-version"
    assert _staged_files(scenario)[0].read_bytes() == (
        b"new-version"
    )

    assert worker.run_once() is True
    assert REGISTRY.get_sample_value(
        "enterprise_indexing_jobs_total",
        failed_labels,
    ) == failed_before + 1
    session.expire_all()
    failed_job = session.get(
        DocumentIndexingJob,
        upload.indexing_job.id,
    )
    stored_document = session.get(
        KnowledgeDocument,
        document.id,
    )

    assert failed_job is not None
    assert failed_job.status == "failed"
    assert failed_job.attempt_count == 2
    assert failed_job.reservation_released_at is None
    assert stored_document is not None
    assert stored_document.status == "ready"
    assert stored_document.version == 1
    assert _target_path(
        scenario,
        "生产手册.txt",
    ).read_bytes() == b"old-version"
    retained_candidates = _staged_files(scenario)
    assert len(retained_candidates) == 1
    assert retained_candidates[0].read_bytes() == (
        b"new-version"
    )

    failed_job.finished_at = (
        datetime.now(timezone.utc)
        - timedelta(hours=25)
    )
    session.commit()

    assert (
        worker.cleanup_expired_failed_candidates()
        == 1
    )
    session.expire_all()
    cleaned_job = session.get(
        DocumentIndexingJob,
        upload.indexing_job.id,
    )
    assert cleaned_job is not None
    assert cleaned_job.staged_candidate_deleted_at is not None
    assert cleaned_job.reservation_released_at is not None
    assert _staged_files(scenario) == []


def test_worker_recovers_after_index_commit_before_job_commit(
    session: Session,
    scenario: Scenario,
) -> None:
    document = _add_ready_document(
        session,
        scenario,
        file_name="恢复测试.txt",
        content=b"old-version",
    )
    upload = _upload(
        session,
        scenario,
        file_name="恢复测试.txt",
        content=b"new-version",
    )
    claimed = DocumentIndexingJobService(
        session=session
    ).claim_next()
    assert claimed is not None
    target_path = _target_path(
        scenario,
        "恢复测试.txt",
    )
    backup_path = (
        target_path.parent
        / f".backup-{claimed.id}.tmp"
    )
    staged_path = _staged_files(scenario)[0]
    target_path.replace(backup_path)
    staged_path.replace(target_path)

    document.status = "ready"
    document.version = claimed.target_version
    document.content_hash = (
        claimed.candidate_content_hash
    )
    document.metadata_json = {"chunk_count": 2}
    claimed.started_at = (
        datetime.now(timezone.utc)
        - timedelta(minutes=10)
    )
    session.commit()

    fake_indexing = FakeCandidateIndexingService(session)
    worker = DocumentIndexingWorker(
        session=session,
        settings=_settings(scenario),
        indexing_service=fake_indexing,
    )

    assert worker.recover_stale_jobs() == 1
    assert worker.run_once() is True

    session.expire_all()
    job = session.get(DocumentIndexingJob, claimed.id)
    stored_document = session.get(
        KnowledgeDocument,
        document.id,
    )

    assert job is not None
    assert job.status == "succeeded"
    assert job.attempt_count == 2
    assert stored_document is not None
    assert stored_document.version == 2
    assert target_path.read_bytes() == b"new-version"
    assert backup_path.exists() is False
    assert _staged_files(scenario) == []


def test_orphan_cleanup_removes_only_old_unreferenced_temporary_files(session, scenario):
    import os, time
    from backend.app.documents.orphan_file_cleanup import cleanup_orphan_files
    document = _add_ready_document(session, scenario, file_name="current.txt", content=b"current")
    root = _target_path(scenario, document.file_name).parent
    staging = root / ".staging"
    staging.mkdir()
    old = [root / f".deleting-{uuid4().hex}.tmp", root / f".backup-{uuid4()}.tmp", staging / f"{uuid4().hex}.txt"]
    recent = root / f".deleting-{uuid4().hex}.tmp"
    unknown = root / "ordinary.tmp"
    for path in [*old, recent, unknown]:
        path.write_bytes(b"temporary")
    for path in old:
        os.utime(path, (time.time() - 90000, time.time() - 90000))
    assert cleanup_orphan_files(session=session, storage_dir=scenario.storage_dir) == 3
    assert all(not path.exists() for path in old)
    assert recent.exists() and unknown.exists()
    assert _target_path(scenario, document.file_name).read_bytes() == b"current"


def test_orphan_cleanup_preserves_task_references_and_possible_only_backup(session, scenario):
    import os, time
    from backend.app.documents.orphan_file_cleanup import cleanup_orphan_files
    upload = _upload(session, scenario, file_name="upload.txt", content=b"candidate")
    root = _target_path(scenario, "upload.txt").parent
    backup = root / f".backup-{upload.indexing_job.id}.tmp"
    deletion = root / f".deleting-{uuid4().hex}.tmp"
    for path in [backup, deletion, *_staged_files(scenario)]:
        if not path.exists():
            path.write_bytes(b"keep")
        os.utime(path, (time.time() - 90000, time.time() - 90000))
    assert cleanup_orphan_files(session=session, storage_dir=scenario.storage_dir) == 0
    assert backup.exists() and deletion.exists() and _staged_files(scenario)
    job = session.get(DocumentIndexingJob, upload.indexing_job.id)
    job.status = "failed"
    session.commit()
    assert cleanup_orphan_files(session=session, storage_dir=scenario.storage_dir) == 0
    assert backup.exists() and deletion.exists()


def test_orphan_cleanup_limit_and_outside_directory_are_respected(session, scenario, tmp_path):
    import os, time
    from backend.app.documents.orphan_file_cleanup import cleanup_orphan_files
    root = _target_path(scenario, "x.txt").parent
    root.mkdir(parents=True)
    outside = tmp_path / f".deleting-{uuid4().hex}.tmp"
    files = [root / f".deleting-{uuid4().hex}.tmp" for _ in range(3)]
    for path in [*files, outside]:
        path.write_bytes(b"temporary")
        os.utime(path, (time.time() - 90000, time.time() - 90000))
    assert cleanup_orphan_files(session=session, storage_dir=scenario.storage_dir, limit=1) == 1
    assert sum(p.exists() for p in files) == 2
    assert outside.exists()
