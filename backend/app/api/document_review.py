# 资料复核接口把已完成索引的文档版本与发布决定绑定，也处理 OCR 确认和制造适用性标注。
"""Inspect and publish an indexed source under the existing editor permission."""
import hashlib
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit_service import AuditService
from ..db.dependencies import get_database_session
from ..db.models import (
    DocumentChunk,
    DocumentIndexingJob,
    DocumentParent,
    KnowledgeDocument,
    Tenant,
)
from ..documents.managed_document_files import (
    ManagedDocumentFileService,
    ManagedDocumentPathError,
)
from ..documents.publication import (
    is_published,
    publication,
    requires_manufacturing_review,
    reviewed_publication,
)
from ..documents.review_metadata import current_review, validate_anchors
from ..security.authorization import AuthorizationDenied, AuthorizationService
from ..security.dependencies import get_current_principal
from ..security.principal import Principal
from ..security.retrieval_scope import RetrievalScope
from .shared_manufacturing_library import refresh_shared_library

router = APIRouter(prefix="/api/knowledge-bases", tags=["document-review"])


class PublicationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    state: Literal["published", "draft", "withdrawn"]
    review_note: str = Field(default="", max_length=2000)
    acknowledge_ocr: bool = False

    @model_validator(mode="after")
    def require_note_when_removing_publication(self):
        self.review_note = self.review_note.strip()
        if self.state in ("withdrawn", "draft") and not self.review_note:
            raise ValueError("撤回或退回待复核时请填写说明。")
        return self


def shared_library_for(request: Request, knowledge_base_id: UUID):
    library = getattr(request.app.state, "shared_manufacturing_library", None)
    return library if library is not None and library.is_managed(knowledge_base_id) else None


def require_writable_documents(request: Request, knowledge_base_id: UUID) -> None:
    if shared_library_for(request, knowledge_base_id) is not None:
        raise HTTPException(403, "制造共享库由发布端统一维护，当前工作区只读。")


def manufacturing_review_enabled(request: Request, knowledge_base_id: UUID) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return (
        knowledge_base_id in getattr(settings, "manufacturing_publisher_kb_ids", ())
        and shared_library_for(request, knowledge_base_id) is None
    )


def authorized_document(session, principal, kb, identifier, *, permission="editor", lock=False, request=None):
    try:
        AuthorizationService(session).require_permission(principal=principal,
            knowledge_base_id=kb, required_permission=permission)
    except AuthorizationDenied as exc:
        raise HTTPException(403, str(exc)) from None
    shared_library = None
    if request is not None:
        shared_library = shared_library_for(request, kb)
        if shared_library is not None:
            refresh_shared_library(request, principal.tenant_id, {kb})
    statement = select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == principal.tenant_id,
        KnowledgeDocument.knowledge_base_id == kb, KnowledgeDocument.id == identifier,
        KnowledgeDocument.status != "deleted").execution_options(populate_existing=True)
    row = session.scalar(statement.with_for_update() if lock else statement)
    if row is None or (shared_library is not None and (row.status != "ready" or not is_published(row))):
        raise HTTPException(404, "文档不存在。")
    return row


def summary(doc):
    return {"id": doc.id, "file_name": doc.file_name, "status": doc.status, "version": doc.version,
        "mime_type": doc.mime_type, "content_hash": doc.content_hash, "publication": publication(doc),
        "quality": (doc.metadata_json or {}).get("quality", {}),
        "manufacturing_review_required": requires_manufacturing_review(doc),
        "chunk_count": (doc.metadata_json or {}).get("chunk_count", 0)}


_DATABASE_SESSION_DEPENDENCY = Depends(get_database_session)
_CURRENT_PRINCIPAL_DEPENDENCY = Depends(get_current_principal)


@router.get("/{knowledge_base_id}/documents/{document_id}/review")
def inspect_document(knowledge_base_id: UUID, document_id: UUID, request: Request, response: Response,
        after_index: int = Query(-1, ge=-1), limit: int = Query(20, ge=1, le=50),
        expected_version: int | None = Query(None, ge=1),
        include_parents: bool = Query(False),
        principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY, session: Session = _DATABASE_SESSION_DEPENDENCY):
    response.headers["Cache-Control"] = "no-store"
    doc = authorized_document(session, principal, knowledge_base_id, document_id, lock=True, request=request)
    if expected_version is not None and expected_version != doc.version:
        raise HTTPException(409, "文档已更新，请重新预览。")
    rows = list(session.scalars(select(DocumentChunk).where(DocumentChunk.tenant_id == principal.tenant_id,
        DocumentChunk.knowledge_base_id == knowledge_base_id, DocumentChunk.document_id == doc.id,
        DocumentChunk.chunk_index > after_index).order_by(DocumentChunk.chunk_index).limit(limit + 1)))
    keys = ("section_path", "chunk_type", "parser", "page_start", "page_end", "quality", "cleaning", "cleaning_version")
    parents = {}
    if include_parents:
        parents = {parent.id: parent for parent in session.scalars(select(DocumentParent).where(
            DocumentParent.tenant_id == principal.tenant_id, DocumentParent.knowledge_base_id == knowledge_base_id,
            DocumentParent.document_id == doc.id, DocumentParent.document_version == doc.version,
            DocumentParent.document_content_hash == doc.content_hash,
            DocumentParent.id.in_({chunk.parent_id for chunk in rows[:limit] if chunk.parent_id})))}
    items = []
    for chunk in rows[:limit]:
        item = {"id": chunk.id, "index": chunk.chunk_index, "content": chunk.content,
            "content_hash": chunk.content_hash, "vector_generation": chunk.vector_generation,
            "metadata": {key: chunk.metadata_json.get(key) for key in keys}}
        if include_parents:
            parent = parents.get(chunk.parent_id) if chunk.parent_id is not None else None
            item["parent"] = ({"id": parent.id, "content": parent.content, "content_hash": parent.content_hash,
                "first_chunk_index": parent.first_chunk_index, "last_chunk_index": parent.last_chunk_index}
                if parent is not None and parent.vector_generation == chunk.vector_generation
                and parent.first_chunk_index <= chunk.chunk_index <= parent.last_chunk_index else None)
        items.append(item)
    return {"document": summary(doc), "items": items,
        "next_after": rows[limit-1].chunk_index if len(rows) > limit else None}


# 调用方提供看到的文档版本和审核修订号，服务端据此确认本次决定针对同一份资料。
@router.put("/{knowledge_base_id}/documents/{document_id}/publication")
def update_publication(knowledge_base_id: UUID, document_id: UUID, payload: PublicationInput,
        request: Request, response: Response, principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
        session: Session = _DATABASE_SESSION_DEPENDENCY):
    response.headers["Cache-Control"] = "no-store"
    # 沿用索引流程的加锁顺序，防止审核时发布正在切换的候选版本。
    session.scalar(select(Tenant).where(Tenant.id == principal.tenant_id).with_for_update())
    doc = authorized_document(session, principal, knowledge_base_id, document_id, lock=True)
    require_writable_documents(request, knowledge_base_id)
    previous = publication(doc)
    if doc.version != payload.expected_version or previous.get("revision", 0) != payload.expected_revision:
        raise HTTPException(409, "文档或复核状态已变化，请重新加载后处理。")
    if payload.state == "published":
        if doc.status != "ready" or not (doc.metadata_json or {}).get("chunk_count"):
            raise HTTPException(409, "仅可发布索引完成且有正文的文档。")
        if (doc.metadata_json or {}).get("quality", {}).get("review_required") and not payload.acknowledge_ocr:
            raise HTTPException(422, "资料含待复核OCR，请核对原件并明确确认识别限制。")
        if manufacturing_review_enabled(request, knowledge_base_id):
            review = current_review(doc)
            if review is None:
                raise HTTPException(409, "请先复核当前版本的制造适用性标注。")
            try:
                validate_anchors(session, doc, review.data)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
    doc.metadata_json = {**dict(doc.metadata_json or {}), "publication": reviewed_publication(doc,
        state=payload.state, actor_id=principal.user_id, note=payload.review_note,
        acknowledge_ocr=payload.acknowledge_ocr)}
    AuditService(session).add(tenant_id=principal.tenant_id, actor_user_id=principal.user_id,
        knowledge_base_id=knowledge_base_id, action="document.publication_changed", resource_type="document",
        resource_id=doc.id, outcome="success", request_id=getattr(request.state, "request_id", None),
        details={"document_version": doc.version, "reason": payload.state})
    session.commit()
    return summary(doc)


@router.get("/{knowledge_base_id}/documents/{document_id}/source")
def document_source(knowledge_base_id: UUID, document_id: UUID, request: Request,
        version: int = Query(..., ge=1), principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
        session: Session = _DATABASE_SESSION_DEPENDENCY):
    doc = authorized_document(session, principal, knowledge_base_id, document_id,
        permission="viewer", request=request)
    if not is_published(doc) or doc.status != "ready":
        authorized_document(session, principal, knowledge_base_id, document_id, permission="editor")
    if doc.version != version:
        raise HTTPException(409, "原件版本已变化，请重新查看文档。")
    shared_library = shared_library_for(request, knowledge_base_id)
    settings = request.app.state.settings
    if shared_library is not None:
        manager = ManagedDocumentFileService(storage_dir=shared_library.source_storage_dir)
    else:
        manager = ManagedDocumentFileService(
            storage_dir=settings.document_storage_dir,
            source_storage_dir=getattr(settings, "document_storage_uri_root", None),
        )
    scope = RetrievalScope(principal.tenant_id, knowledge_base_id=knowledge_base_id)
    try:
        path = manager.resolve_target_uri(doc.storage_uri, scope=scope)
        if not path.is_file() and doc.status != "ready":
            job = session.scalar(select(DocumentIndexingJob).where(DocumentIndexingJob.tenant_id == principal.tenant_id,
                DocumentIndexingJob.document_id == doc.id, DocumentIndexingJob.candidate_content_hash == doc.content_hash,
                DocumentIndexingJob.target_version == doc.version).order_by(DocumentIndexingJob.created_at.desc()).limit(1))
            if job is None:
                raise FileNotFoundError()
            path = manager.resolve_staged_uri(job.staged_storage_uri, scope=scope)
        if path.stat().st_size > request.app.state.settings.max_upload_bytes:
            raise HTTPException(413, "原件超过预览大小限制。")
        content = path.read_bytes()
    except (OSError, ManagedDocumentPathError):
        raise HTTPException(404, "受管原件暂不可用。") from None
    if hashlib.sha256(content).hexdigest() != doc.content_hash:
        raise HTTPException(409, "原件正在更新或指纹不一致，请稍后重新加载。")
    mime = "application/pdf" if doc.mime_type == "application/pdf" else "application/octet-stream"
    return Response(content, media_type=mime, headers={"Cache-Control":"no-store",
        "X-Content-Type-Options":"nosniff", "Content-Disposition": "inline; filename*=UTF-8''" + quote(doc.file_name)})
