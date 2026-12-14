# 知识库和文档管理入口，包含资料上传、索引状态查询、引用预览和删除操作。
# 文档发布与复核由 document_review 的接口负责。
from datetime import datetime
from typing import Annotated, cast
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit_service import AuditService
from ..db.dependencies import get_database_session
from ..db.models import (
    DocumentChunk,
    DocumentIndexingJob,
    DocumentListRevision,
    KnowledgeBase,
    KnowledgeDocument,
    Tenant,
)
from ..documents.document_deletion_service import (
    DocumentDeletionService,
    DocumentNotFoundError,
)
from ..documents.document_upload_service import (
    DocumentUploadConflict,
    DocumentUploadService,
    InvalidUpload,
    UploadTooLarge,
)
from ..documents.managed_document_files import (
    ManagedDocumentFileService,
    ManagedDocumentPathError,
)
from ..documents.publication import (
    publication,
    published_predicate,
    requires_manufacturing_review,
)
from ..governance.tenant_document_quota_service import (
    TenantDocumentQuotaExceeded,
)
from ..indexing.document_indexing_job_service import (
    ActiveDocumentIndexingJobExists,
    DocumentIndexingJobConflict,
    DocumentIndexingJobNotFound,
    DocumentIndexingJobService,
    InvalidJobTransition,
)
from ..knowledge.retrieval.chunk_repository import ChunkRepository
from ..schemas import (
    AuditEventListResponse,
    AuditEventSummary,
    CitationPreview,
    DocumentIndexingJobDetail,
    DocumentIndexingJobListResponse,
    DocumentIndexingJobSummary,
    KnowledgeBaseListResponse,
    KnowledgeBasePublicationMode,
    KnowledgeBaseSummary,
    KnowledgeDocumentListResponse,
    KnowledgeDocumentSummary,
    KnowledgeDocumentUploadResponse,
    PublicationMode,
)
from ..security.authorization import (
    AuthorizationDenied,
    AuthorizationService,
)
from ..security.dependencies import (
    get_current_principal,
)
from ..security.principal import Principal
from ..security.retrieval_scope import RetrievalScope
from .document_review import (
    manufacturing_review_enabled,
    require_writable_documents,
    shared_library_for,
)
from .shared_manufacturing_library import refresh_shared_library

router = APIRouter(
    prefix="/api/knowledge-bases",
    tags=["knowledge-bases"],
)


def _indexing_job_detail(
    job: DocumentIndexingJob,
) -> DocumentIndexingJobDetail:
    return DocumentIndexingJobDetail(
        id=job.id,
        document_id=job.document_id,
        status=job.status,
        target_version=job.target_version,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        indexed_chunk_count=job.indexed_chunk_count,
        last_error=job.last_error,
        available_at=job.available_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )

def _load_document_list(
    session: Session,
    *,
    tenant_id: UUID,
    knowledge_base_id: UUID,
    published_only: bool = False,
) -> KnowledgeDocumentListResponse:
    query = select(KnowledgeDocument).where(
        KnowledgeDocument.tenant_id == tenant_id,
        KnowledgeDocument.knowledge_base_id == knowledge_base_id,
    )
    if published_only:
        query = query.where(KnowledgeDocument.status == "ready", published_predicate())
    documents = session.scalars(
        query.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id)
    ).all()

    return KnowledgeDocumentListResponse(
        items=[
            KnowledgeDocumentSummary(
                id=document.id,
                file_name=document.file_name,
                mime_type=document.mime_type,
                status=document.status,
                version=document.version,
                chunk_count=_document_chunk_count(document),
                created_at=document.created_at,
                updated_at=document.updated_at,
                publication=publication(document),
                quality=cast(dict, (document.metadata_json or {}).get("quality", {})),
                manufacturing_review_required=requires_manufacturing_review(document),
            )
            for document in documents
        ]
    )

_DATABASE_SESSION_DEPENDENCY = Depends(get_database_session)
_CURRENT_PRINCIPAL_DEPENDENCY = Depends(get_current_principal)


@router.get(
    "",
    response_model=KnowledgeBaseListResponse,
)
def list_accessible_knowledge_bases(
    request: Request,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> KnowledgeBaseListResponse:
    """列出当前用户有权查询的知识库。"""
    authorization = AuthorizationService(session)

    permissions = authorization.list_permissions(principal=principal)
    readable_ids = set(permissions)

    if not readable_ids:
        return KnowledgeBaseListResponse(items=[])

    knowledge_bases = session.scalars(
        select(KnowledgeBase)
        .where(
            KnowledgeBase.tenant_id
            == principal.tenant_id,
            KnowledgeBase.id.in_(readable_ids),
            KnowledgeBase.status == "active",
        )
        .order_by(KnowledgeBase.name)
    ).all()

    items: list[KnowledgeBaseSummary] = []

    for knowledge_base in knowledge_bases:
        permission = permissions.get(knowledge_base.id)

        if permission is None:
            continue

        items.append(
            KnowledgeBaseSummary(
                id=knowledge_base.id,
                name=knowledge_base.name,
                visibility=knowledge_base.visibility,
                permission=permission,
                publication_mode=cast(PublicationMode, knowledge_base.publication_mode),
                manufacturing_review_enabled=manufacturing_review_enabled(request, knowledge_base.id),
                documents_read_only=shared_library_for(request, knowledge_base.id) is not None,
            )
        )

    return KnowledgeBaseListResponse(items=items)


@router.put("/{knowledge_base_id}/publication-mode", response_model=KnowledgeBasePublicationMode)
def update_knowledge_base_publication_mode(
    knowledge_base_id: UUID,
    payload: KnowledgeBasePublicationMode,
    request: Request,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> KnowledgeBasePublicationMode:
    """更改后续索引完成时使用的文档发布方式。"""
    # 沿用索引切换时的租户先加锁顺序，提交前切换策略不会与发布决定交错。
    session.scalar(select(Tenant.id).where(Tenant.id == principal.tenant_id).with_for_update())
    try:
        AuthorizationService(session).require_permission(
            principal=principal, knowledge_base_id=knowledge_base_id, required_permission="admin",
        )
    except AuthorizationDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    require_writable_documents(request, knowledge_base_id)
    knowledge_base = session.scalar(select(KnowledgeBase).where(
        KnowledgeBase.id == knowledge_base_id,
        KnowledgeBase.tenant_id == principal.tenant_id,
        KnowledgeBase.status == "active",
    ).with_for_update().execution_options(populate_existing=True))
    if knowledge_base is None:
        raise HTTPException(403, "没有权限访问该知识库。")

    if knowledge_base.publication_mode != payload.publication_mode:
        knowledge_base.publication_mode = payload.publication_mode
        AuditService(session).add(
            tenant_id=principal.tenant_id, actor_user_id=principal.user_id,
            knowledge_base_id=knowledge_base_id, action="knowledge_base.publication_mode_changed",
            resource_type="knowledge_base", resource_id=knowledge_base_id, outcome="success",
            request_id=getattr(request.state, "request_id", None), details={"reason": payload.publication_mode},
        )
    session.commit()
    return payload


def _document_chunk_count(
    document: KnowledgeDocument,
) -> int:
    value = document.metadata_json.get(
        "chunk_count",
        0,
    )

    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
    ):
        return value

    return 0

def _get_document_list_revision(
        session: Session,
        *,
        tenant_id: UUID,
        knowledge_base_id: UUID,
) -> UUID | None:
    return session.scalar(
        select(DocumentListRevision.revision).where(
            DocumentListRevision.tenant_id == tenant_id,
            DocumentListRevision.knowledge_base_id == knowledge_base_id,
        )
    )

@router.get(
    "/{knowledge_base_id}/documents",
    response_model=KnowledgeDocumentListResponse,
)
def list_knowledge_base_documents(
    knowledge_base_id: UUID,
    request: Request,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> KnowledgeDocumentListResponse:
    """列出当前用户有权查看的知识库文档。"""
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="viewer",
        )

    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    tenant_id = principal.tenant_id
    if shared_library_for(request, knowledge_base_id) is not None:
        refresh_shared_library(request, tenant_id, {knowledge_base_id})
        return _load_document_list(
            session,
            tenant_id=tenant_id,
            knowledge_base_id=knowledge_base_id,
            published_only=True,
        )

    cache = getattr(request.app.state, "document_list_cache", None)
    revision = None
    cache_key = None

    if cache is not None:
        revision = _get_document_list_revision(
            session,
            tenant_id=tenant_id,
            knowledge_base_id=knowledge_base_id,
        )
        if revision is not None:
            cache_key = cache.key(
                tenant_id=tenant_id,
                knowledge_base_id=knowledge_base_id,
                revision=revision,
            )
            try:
                cached = cache.get(cache_key)
            except RedisError:
                cache_key = None
            else:
                if cached is not None:
                    return cached

    result = _load_document_list(
        session,
        tenant_id=tenant_id,
        knowledge_base_id=knowledge_base_id,
    )

    if cache is not None and cache_key is not None:
        current_revision = _get_document_list_revision(
            session,
            tenant_id=tenant_id,
            knowledge_base_id=knowledge_base_id,
        )
        if current_revision == revision:
            try:
                cache.set(cache_key, result)
            except RedisError:
                pass

    return result

@router.get("/{knowledge_base_id}/documents/{document_id}/chunks/{chunk_id}", response_model=CitationPreview)
def preview_citation(
    knowledge_base_id: UUID,
    document_id: UUID,
    chunk_id: str,
    response: Response,
    parent_id: str | None = Query(default=None, min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$'),
    expected_version: Annotated[int | None, Query(ge=1)] = None,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
    # FastAPI 要求注入参数标为 Request，直接调用预览函数时仍可省略。
    request: Request = None,  # pyright: ignore[reportArgumentType]
) -> CitationPreview:
    """重新鉴权后预览当前索引中引用的原文；失效引用不会替换为其他分块。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        AuthorizationService(session).require_permission(
            principal=principal, knowledge_base_id=knowledge_base_id, required_permission="viewer",
        )
    except AuthorizationDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if request is not None:
        refresh_shared_library(request, principal.tenant_id, {knowledge_base_id})
    row = session.execute(select(DocumentChunk, KnowledgeDocument).join(
        KnowledgeDocument,
        (KnowledgeDocument.id == DocumentChunk.document_id)
        & (KnowledgeDocument.tenant_id == DocumentChunk.tenant_id)
        & (KnowledgeDocument.knowledge_base_id == DocumentChunk.knowledge_base_id),
    ).where(
        DocumentChunk.id == chunk_id, DocumentChunk.document_id == document_id,
        DocumentChunk.tenant_id == principal.tenant_id, DocumentChunk.knowledge_base_id == knowledge_base_id,
        KnowledgeDocument.status == "ready",
        published_predicate(),
    )).first()
    if row is None:
        raise HTTPException(status_code=404, detail="引用原文已不可用，文档可能已更新或删除，请重新提问。")
    chunk, document = row
    if expected_version is not None and document.version != expected_version:
        raise HTTPException(status_code=409, detail="引用文档版本已变化，请重新查询。")
    content, section = chunk.content, str(chunk.metadata_json.get('section_path',''))
    page_start, page_end = chunk.metadata_json.get("page_start"), chunk.metadata_json.get("page_end")
    if parent_id is not None:
        repository = ChunkRepository(session)
        # 用已授权的子块核对父块，确保预览仍指向这条引用绑定的索引内容。
        anchor = repository._stored(chunk, document)
        parents = repository.parent_chunks(scope=RetrievalScope(principal.tenant_id, knowledge_base_id=knowledge_base_id),
            expected={chunk.id:{**anchor.metadata, 'parent_id':parent_id}})
        if not parents or parents[0].metadata.get('parent_id')!=parent_id:
            raise HTTPException(status_code=404, detail='引用父块已不可用，请重新提问。')
        content, section = parents[0].content, str(parents[0].metadata.get('section_path',''))
        parent_meta = parents[0].metadata
        siblings = session.scalars(select(DocumentChunk).where(
            DocumentChunk.tenant_id == principal.tenant_id, DocumentChunk.knowledge_base_id == knowledge_base_id,
            DocumentChunk.document_id == document_id,
            DocumentChunk.chunk_index.between(parent_meta["parent_first_index"], parent_meta["parent_last_index"])))
        spans = [(s.metadata_json.get("page_start"), s.metadata_json.get("page_end")) for s in siblings]
        starts = [s for s, e in spans if type(s) is int and type(e) is int and 1 <= s <= e]
        ends = [e for s, e in spans if type(s) is int and type(e) is int and 1 <= s <= e]
        page_start, page_end = (min(starts), max(ends)) if len(starts) == len(spans) and starts else (None, None)
    return CitationPreview(document_id=document.id, document_name=document.file_name,
                           document_version=document.version, chunk_id=chunk.id,
                           section_path=section, content=content,
                           page_start=page_start,
                           page_end=page_end, mime_type=document.mime_type,
                           quality=(document.metadata_json or {}).get("quality", {}))


_UPLOAD_FILE = File(...)


@router.post(
    "/{knowledge_base_id}/documents",
    response_model=KnowledgeDocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def upload_knowledge_base_document(
    knowledge_base_id: UUID,
    request: Request,
    response: Response,
    file: UploadFile = _UPLOAD_FILE,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> KnowledgeDocumentUploadResponse:
    """暂存上传文件并创建异步索引任务。"""
    request_id = uuid4().hex
    response.headers["X-Request-ID"] = request_id
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="editor",
        )

    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    require_writable_documents(request, knowledge_base_id)

    scope = RetrievalScope(
        tenant_id=principal.tenant_id,
        knowledge_base_id=knowledge_base_id,
    )

    settings = request.app.state.settings

    upload_service = DocumentUploadService(
        session=session,
        storage_dir=settings.document_storage_dir,
        max_upload_bytes=settings.max_upload_bytes,
        storage_uri_root=getattr(settings, "document_storage_uri_root", None),
    )

    try:
        result = upload_service.upload(
            file_name=file.filename or "",
            source=file.file,
            scope=scope,
            created_by_user_id=principal.user_id,
            manufacturing_review_required=manufacturing_review_enabled(request, knowledge_base_id),
            request_id=request_id,
        )

    except UploadTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc

    except InvalidUpload as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    except TenantDocumentQuotaExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
            headers={
                "X-Tenant-Quota-Resource": exc.resource,
                "X-Tenant-Quota-Limit": str(exc.limit),
                "X-Tenant-Quota-Used": str(exc.used),
            },
        ) from exc

    except (
        ActiveDocumentIndexingJobExists,
        DocumentUploadConflict,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="文档上传任务创建失败，请稍后重试。",
        ) from exc

    document = result.document
    indexing_job = result.indexing_job

    return KnowledgeDocumentUploadResponse(
        document=KnowledgeDocumentSummary(
            id=document.id,
            file_name=document.file_name,
            mime_type=document.mime_type,
            status=document.status,
            version=document.version,
            chunk_count=_document_chunk_count(
                document
            ),
            created_at=document.created_at,
            updated_at=document.updated_at,
            manufacturing_review_required=requires_manufacturing_review(document),
        ),
        indexing_job=DocumentIndexingJobSummary(
            id=indexing_job.id,
            status=indexing_job.status,
            target_version=(
                indexing_job.target_version
            ),
            attempt_count=(
                indexing_job.attempt_count
            ),
            max_attempts=indexing_job.max_attempts,
            created_at=indexing_job.created_at,
            updated_at=indexing_job.updated_at,
        ),
    )


@router.get(
    "/{knowledge_base_id}/indexing-jobs/{job_id}",
    response_model=DocumentIndexingJobDetail,
)
def get_document_indexing_job(
    knowledge_base_id: UUID,
    job_id: UUID,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> DocumentIndexingJobDetail:
    """查询当前知识库中的文档索引任务。"""
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="editor",
        )

    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    scope = RetrievalScope(
        tenant_id=principal.tenant_id,
        knowledge_base_id=knowledge_base_id,
    )

    try:
        job = DocumentIndexingJobService(
            session=session
        ).get(
            scope=scope,
            job_id=job_id,
        )

    except DocumentIndexingJobNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return _indexing_job_detail(job)


@router.get(
    "/{knowledge_base_id}/indexing-jobs",
    response_model=DocumentIndexingJobListResponse,
)
def list_document_indexing_jobs(
    knowledge_base_id: UUID,
    job_status: str | None = Query(
        default=None,
        alias="status",
    ),
    document_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> DocumentIndexingJobListResponse:
    """列出当前知识库中最近的文档索引任务。"""
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="editor",
        )
    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    scope = RetrievalScope(
        tenant_id=principal.tenant_id,
        knowledge_base_id=knowledge_base_id,
    )

    try:
        jobs = DocumentIndexingJobService(
            session=session
        ).list_jobs(
            scope=scope,
            status=job_status,
            document_id=document_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    return DocumentIndexingJobListResponse(
        items=[
            _indexing_job_detail(job)
            for job in jobs
        ]
    )


@router.post(
    "/{knowledge_base_id}/indexing-jobs/{job_id}/retry",
    response_model=DocumentIndexingJobDetail,
)
def retry_document_indexing_job(
    knowledge_base_id: UUID,
    job_id: UUID,
    request: Request,
    response: Response,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> DocumentIndexingJobDetail:
    """把保留了候选文件的最终失败任务重新加入队列。"""
    request_id = uuid4().hex
    response.headers["X-Request-ID"] = request_id
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="editor",
        )
    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    require_writable_documents(request, knowledge_base_id)

    scope = RetrievalScope(
        tenant_id=principal.tenant_id,
        knowledge_base_id=knowledge_base_id,
    )
    service = DocumentIndexingJobService(
        session=session
    )

    try:
        job = service.get(scope=scope, job_id=job_id)

        if job.status != "failed":
            raise InvalidJobTransition(
                "只有最终失败的任务可以人工重试。"
            )

        settings = request.app.state.settings
        file_service = ManagedDocumentFileService(
            storage_dir=settings.document_storage_dir,
            source_storage_dir=getattr(settings, "document_storage_uri_root", None),
        )

        def validate_candidate(
            locked_job: DocumentIndexingJob,
        ) -> None:
            file_service.require_staged_candidate(
                staged_storage_uri=(
                    locked_job.staged_storage_uri
                ),
                scope=scope,
                expected_content_hash=(
                    locked_job.candidate_content_hash
                ),
            )

        job = service.retry_failed(
            scope=scope,
            job_id=job_id,
            candidate_validator=validate_candidate,
            actor_user_id=principal.user_id,
            request_id=request_id,
        )
    except DocumentIndexingJobNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (
        DocumentIndexingJobConflict,
        InvalidJobTransition,
        FileNotFoundError,
        ManagedDocumentPathError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return _indexing_job_detail(job)


@router.delete(
    "/{knowledge_base_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_knowledge_base_document(
    knowledge_base_id: UUID,
    document_id: UUID,
    request: Request,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> Response:
    """删除指定知识库中的文档。"""
    request_id = uuid4().hex
    authorization = AuthorizationService(session)

    try:
        authorization.require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="editor",
        )

    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    require_writable_documents(request, knowledge_base_id)

    scope = RetrievalScope(
        tenant_id=principal.tenant_id,
        knowledge_base_id=knowledge_base_id,
    )

    settings = request.app.state.settings
    deletion_service = DocumentDeletionService(
        session=session,
        storage_dir=settings.document_storage_dir,
        storage_uri_root=getattr(settings, "document_storage_uri_root", None),
    )

    try:
        deletion_service.delete(
            scope=scope,
            document_id=document_id,
            actor_user_id=principal.user_id,
            request_id=request_id,
        )

    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=(
                status.HTTP_500_INTERNAL_SERVER_ERROR
            ),
            detail="文档删除失败，请稍后重试。",
        ) from exc

    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"X-Request-ID": request_id},
    )


@router.get(
    "/{knowledge_base_id}/audit-events",
    response_model=AuditEventListResponse,
)
def list_knowledge_base_audit_events(
    knowledge_base_id: UUID,
    action: str | None = None,
    outcome: str | None = None,
    before: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> AuditEventListResponse:
    """仅允许知识库管理员查询租户隔离的审计事件。"""
    try:
        AuthorizationService(session).require_permission(
            principal=principal,
            knowledge_base_id=knowledge_base_id,
            required_permission="admin",
        )
    except AuthorizationDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    try:
        events = AuditService(
            session
        ).list_for_knowledge_base(
            tenant_id=principal.tenant_id,
            knowledge_base_id=knowledge_base_id,
            action=action,
            outcome=outcome,
            before=before,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    return AuditEventListResponse(
        items=[
            AuditEventSummary(
                id=event.id,
                actor_user_id=event.actor_user_id,
                knowledge_base_id=event.knowledge_base_id,
                action=event.action,
                resource_type=event.resource_type,
                resource_id=event.resource_id,
                outcome=event.outcome,
                request_id=event.request_id,
                details=event.details_json,
                occurred_at=event.occurred_at,
            )
            for event in events
        ]
    )
