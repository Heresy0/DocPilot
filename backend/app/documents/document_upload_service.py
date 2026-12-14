# 连接上传接口与索引队列。服务在暂存文件后检查租户容量，再登记文档和候选版本的处理任务。
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit_service import (
    AuditService,
    log_committed_audit_event,
)
from ..db.models import (
    DocumentIndexingJob,
    KnowledgeDocument,
)
from ..governance.tenant_document_quota_service import (
    TenantDocumentQuotaExceeded,
    TenantDocumentQuotaService,
)
from ..indexing.document_indexing_job_service import (
    DocumentIndexingJobService,
)
from ..knowledge.rag import calculate_source_id
from ..monitoring.metrics import (
    record_tenant_upload_quota_rejection,
)
from ..security.retrieval_scope import RetrievalScope
from .document_staging_service import (
    DocumentStagingService,
    InvalidUpload,
    UnsupportedUploadType,
    UploadTooLarge,
)
from .managed_document_files import ManagedDocumentFileService
from .publication import (
    is_published,
    pending_publication,
    require_review,
    requires_manufacturing_review,
)

logger = logging.getLogger(__name__)


__all__ = [
    "DocumentUploadConflict", "DocumentUploadResult", "DocumentUploadService",
    "InvalidUpload", "UnsupportedUploadType", "UploadTooLarge",
]


class DocumentUploadConflict(RuntimeError):
    """同一文档正在创建或处理上传任务。"""


@dataclass(frozen=True, slots=True)
class DocumentUploadResult:
    document: KnowledgeDocument
    indexing_job: DocumentIndexingJob


class DocumentUploadService:
    """安全暂存上传文件并创建持久化索引任务。"""

    def __init__(
        self,
        *,
        session: Session,
        storage_dir: str | Path,
        max_upload_bytes: int,
        storage_uri_root: str | Path | None = None,
    ) -> None:
        self._session = session
        self._file_service = ManagedDocumentFileService(storage_dir=storage_dir, source_storage_dir=storage_uri_root)
        self._staging_service = DocumentStagingService(
            storage_dir=storage_dir,
            max_upload_bytes=max_upload_bytes,
        )
        self._job_service = DocumentIndexingJobService(
            session=session
        )
        self._quota_service = TenantDocumentQuotaService(
            session
        )

    # 接收上传文件流和目标知识库范围，返回文档记录及已排队的索引任务供接口查询。
    def upload(
        self,
        *,
        file_name: str,
        source: BinaryIO,
        scope: RetrievalScope,
        created_by_user_id: UUID,
        manufacturing_review_required: bool = False,
        request_id: str | None = None,
    ) -> DocumentUploadResult:
        staged_document = self._staging_service.stage(
            file_name=file_name,
            source=source,
            scope=scope,
        )
        try:
            target_path = self._file_service.canonical_path(staged_document.target_path)
            source_id = calculate_source_id(target_path)
            final_storage_uri = target_path.as_uri()
            tenant = self._quota_service.lock_tenant(
                scope.tenant_id
            )
            document = self._session.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.tenant_id
                    == scope.tenant_id,
                    KnowledgeDocument.knowledge_base_id
                    == scope.knowledge_base_id,
                    KnowledgeDocument.source_id
                    == source_id,
                )
                .with_for_update()
            )

            self._quota_service.require_capacity(
                tenant=tenant,
                candidate_size_bytes=(
                    staged_document.size_bytes
                ),
                creates_document=document is None,
            )

            if document is None:
                document = KnowledgeDocument(
                    tenant_id=scope.tenant_id,
                    knowledge_base_id=(
                        scope.knowledge_base_id
                    ),
                    created_by_user_id=(
                        created_by_user_id
                    ),
                    source_id=source_id,
                    file_name=(
                        staged_document.file_name
                    ),
                    storage_uri=final_storage_uri,
                    mime_type=staged_document.mime_type,
                    content_hash=(
                        staged_document.content_hash
                    ),
                    status="pending",
                    version=1,
                    metadata_json={"publication": pending_publication()},
                )
                self._session.add(document)
                self._session.flush()
                target_version = 1

            elif document.status == "ready":
                # 已索引文档的当前版本由 Worker 切换，此处只确定候选文件的目标版本。
                candidate_is_unchanged = (
                    document.file_name
                    == staged_document.file_name
                    and document.storage_uri
                    == final_storage_uri
                    and document.mime_type
                    == staged_document.mime_type
                    and document.content_hash
                    == staged_document.content_hash
                )
                target_version = (
                    document.version
                    if candidate_is_unchanged
                    else document.version + 1
                )

            else:
                # 首次索引失败后仍然复用初始版本；此时没有
                # 可供检索的旧版本需要保留。
                document.created_by_user_id = (
                    created_by_user_id
                )
                document.file_name = (
                    staged_document.file_name
                )
                document.storage_uri = final_storage_uri
                document.mime_type = (
                    staged_document.mime_type
                )
                document.content_hash = (
                    staged_document.content_hash
                )
                document.status = "pending"
                document.last_error = None
                target_version = document.version
                self._session.flush()

            if manufacturing_review_required and target_version == document.version:
                # 新文档或沿用当前内容时现在生效。换版由索引任务在新版本就绪时生效。
                if not requires_manufacturing_review(document) and is_published(document):
                    require_review(document)
                document.metadata_json = {**document.metadata_json, "manufacturing_review_required": True}

            # 文档记录、队列任务和上传审计在同一次提交后对其他会话可见。
            indexing_job = self._job_service.create(
                scope=scope,
                document_id=document.id,
                requested_by_user_id=(
                    created_by_user_id
                ),
                staged_storage_uri=(
                    self._file_service.canonical_path(staged_document.staged_path).as_uri()
                ),
                candidate_file_name=(
                    staged_document.file_name
                ),
                candidate_mime_type=(
                    staged_document.mime_type
                ),
                candidate_content_hash=(
                    staged_document.content_hash
                ),
                candidate_size_bytes=(
                    staged_document.size_bytes
                ),
                manufacturing_review_required=manufacturing_review_required,
                target_version=target_version,
                commit=False,
            )
            audit_event = AuditService(
                self._session
            ).add(
                tenant_id=scope.tenant_id,
                actor_user_id=created_by_user_id,
                knowledge_base_id=(
                    scope.knowledge_base_id
                ),
                action="document.upload_requested",
                resource_type="document",
                resource_id=document.id,
                outcome="success",
                request_id=request_id,
                details={
                    "indexing_job_id": str(
                        indexing_job.id
                    ),
                    "target_version": target_version,
                },
            )
            self._session.commit()
            self._session.refresh(document)
            self._session.refresh(indexing_job)
            log_committed_audit_event(audit_event)

        except TenantDocumentQuotaExceeded as exc:
            self._session.rollback()
            self._staging_service.discard(
                staged_document
            )
            record_tenant_upload_quota_rejection(
                exc.resource
            )
            try:
                AuditService(self._session).record(
                    tenant_id=scope.tenant_id,
                    actor_user_id=created_by_user_id,
                    knowledge_base_id=(
                        scope.knowledge_base_id
                    ),
                    action="document.upload_requested",
                    resource_type="tenant_quota",
                    outcome="denied",
                    request_id=request_id,
                    details={
                        "reason": exc.resource,
                        "limit": exc.limit,
                        "used": exc.used,
                        "requested": exc.requested,
                    },
                )
            except Exception:
                logger.exception(
                    "租户上传配额拒绝审计写入失败"
                )
            raise

        except IntegrityError as exc:
            self._session.rollback()
            self._staging_service.discard(
                staged_document
            )
            raise DocumentUploadConflict(
                "同名文档正在上传，请稍后重试。"
            ) from exc

        except Exception:
            self._session.rollback()
            self._staging_service.discard(
                staged_document
            )
            raise

        return DocumentUploadResult(
            document=document,
            indexing_job=indexing_job,
        )
