# 通用问答与资料管理的 HTTP 数据模型，约定输入字段、类型检查和返回结构。
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .knowledge.answer.models import AnswerResult


class KnowledgeQuestionRequest(BaseModel):
    # 缺省或 null：所有当前可访问知识库；指定 ID：单库筛选。
    knowledge_base_id: UUID | None = None
    conversation_id: UUID | None = None
    question: str = Field(
        min_length=1,
        max_length=1000,
    )


# 在业务层的回答和引用上附加接口信息。run_id 可用于提交反馈，conversation_id 用于后续追问。
class KnowledgeQuestionResponse(AnswerResult):
    run_id: UUID | None = None
    snapshot_status: str | None = None
    conversation_id: UUID | None = None
    conversation_context_ms: float | None = None


PublicationMode = Literal["manual", "auto"]


class KnowledgeBasePublicationMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publication_mode: PublicationMode


class KnowledgeBaseSummary(BaseModel):
    id: UUID
    name: str
    visibility: str
    permission: str
    publication_mode: PublicationMode
    manufacturing_review_enabled: bool = False
    documents_read_only: bool = False


class KnowledgeBaseListResponse(BaseModel):
    items: list[KnowledgeBaseSummary]


class KnowledgeDocumentSummary(BaseModel):
    id: UUID
    file_name: str
    mime_type: str
    status: str
    version: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    publication: dict = Field(default_factory=dict)
    quality: dict = Field(default_factory=dict)
    manufacturing_review_required: bool = False


class KnowledgeDocumentListResponse(BaseModel):
    items: list[KnowledgeDocumentSummary]


class CitationPreview(BaseModel):
    document_id: UUID
    document_name: str
    document_version: int
    chunk_id: str
    section_path: str
    content: str
    page_start: int | None = None
    page_end: int | None = None
    mime_type: str | None = None
    quality: dict = Field(default_factory=dict)


class DocumentIndexingJobSummary(BaseModel):
    id: UUID
    status: str
    target_version: int
    attempt_count: int
    max_attempts: int
    created_at: datetime
    updated_at: datetime


class DocumentIndexingJobDetail(
    DocumentIndexingJobSummary
):
    document_id: UUID
    indexed_chunk_count: int | None
    last_error: str | None
    available_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DocumentIndexingJobListResponse(BaseModel):
    items: list[DocumentIndexingJobDetail]


# 上传接口返回当前文档记录和后台任务。任务追踪候选版本，文档记录可能仍指向旧版本。
class KnowledgeDocumentUploadResponse(BaseModel):
    document: KnowledgeDocumentSummary
    indexing_job: DocumentIndexingJobSummary


class AuditEventSummary(BaseModel):
    id: UUID
    actor_user_id: UUID | None
    knowledge_base_id: UUID | None
    action: str
    resource_type: str
    resource_id: str | None
    outcome: str
    request_id: str | None
    details: dict[str, object]
    occurred_at: datetime


class AuditEventListResponse(BaseModel):
    items: list[AuditEventSummary]
