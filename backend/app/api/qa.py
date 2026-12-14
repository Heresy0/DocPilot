# 通用问答的 HTTP 边界，串起知识库授权、限流、通用回答服务与成功审计。
# 有会话 ID 时交给 ConversationAnswerService 管理多轮上下文，最终仍由同一回答服务处理。
import logging
from time import perf_counter
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from sqlalchemy.orm import Session

from ..audit_service import AuditService
from ..db.dependencies import get_database_session
from ..governance.tenant_concurrency_limiter import (
    ConcurrencyDecision,
    ConcurrencyLease,
    ConcurrencyLimiterUnavailable,
    TenantConcurrencyExceeded,
    TenantConcurrencyLimiter,
    maintain_concurrency_lease,
)
from ..governance.tenant_rate_limiter import (
    RateLimitDecision,
    RateLimiterUnavailable,
    TenantRateLimiter,
    TenantRateLimitExceeded,
)
from ..knowledge.answer_service import AnswerService
from ..knowledge.conversation.store import (
    ConversationBusy,
    ConversationNotFound,
    invalidate_owned_context,
)
from ..model_usage import usage_context
from ..monitoring.metrics import record_qa_request
from ..monitoring.observability import event_message
from ..quality.capture import QA_SNAPSHOTS, capture_snapshot
from ..quality.service import save_run
from ..schemas import (
    KnowledgeQuestionRequest,
    KnowledgeQuestionResponse,
)
from ..security.authorization import (
    AuthorizationDenied,
    AuthorizationService,
)
from ..security.dependencies import (
    get_current_principal,
)
from ..security.principal import Principal
from .shared_manufacturing_library import refresh_shared_library

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/qa",
    tags=["qa"],
)


def get_answer_service(
    request: Request,
) -> AnswerService:
    """从应用状态中取得共享回答服务。"""
    return request.app.state.answer_service


_DATABASE_SESSION_DEPENDENCY = Depends(get_database_session)


def get_audit_service(
    session: Session = _DATABASE_SESSION_DEPENDENCY,
) -> AuditService:
    return AuditService(session)


def get_tenant_rate_limiter(
    request: Request,
) -> TenantRateLimiter:
    return request.app.state.tenant_rate_limiter


def rate_limit_headers(
    decision: RateLimitDecision,
) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(decision.limit),
        "X-RateLimit-Remaining": str(
            decision.remaining
        ),
        "X-RateLimit-Reset-After": str(
            decision.reset_after_seconds
        ),
    }


def get_tenant_concurrency_limiter(
    request: Request,
) -> TenantConcurrencyLimiter:
    return (
        request.app.state
        .tenant_concurrency_limiter
    )


def concurrency_headers(
    decision: ConcurrencyDecision,
) -> dict[str, str]:
    return {
        "X-Concurrency-Limit": str(
            decision.limit
        ),
        "X-Concurrency-Remaining": str(
            decision.remaining
        ),
    }


_TENANT_CONCURRENCY_LIMITER_DEPENDENCY = Depends(get_tenant_concurrency_limiter)
_TENANT_RATE_LIMITER_DEPENDENCY = Depends(get_tenant_rate_limiter)
_AUDIT_SERVICE_DEPENDENCY = Depends(get_audit_service)
_ANSWER_SERVICE_DEPENDENCY = Depends(get_answer_service)
_CURRENT_PRINCIPAL_DEPENDENCY = Depends(get_current_principal)


@router.post(
    "",
    response_model=KnowledgeQuestionResponse,
    response_model_exclude_unset=True,
)
def answer_question(
    payload: KnowledgeQuestionRequest,
    request: Request,
    response: Response,
    principal: Principal = _CURRENT_PRINCIPAL_DEPENDENCY,
    session: Session = _DATABASE_SESSION_DEPENDENCY,
    answer_service: AnswerService = _ANSWER_SERVICE_DEPENDENCY,
    audit_service: AuditService = _AUDIT_SERVICE_DEPENDENCY,
    rate_limiter: TenantRateLimiter = _TENANT_RATE_LIMITER_DEPENDENCY,
    concurrency_limiter: TenantConcurrencyLimiter = _TENANT_CONCURRENCY_LIMITER_DEPENDENCY,
) -> KnowledgeQuestionResponse:
    """在授权知识库范围内执行问答。"""
    request_id = uuid4().hex
    started = perf_counter()
    response.headers["X-Request-ID"] = request_id

    common_fields = {
        "request_id": request_id,
        "user_id": str(principal.user_id),
        "tenant_id": str(principal.tenant_id),
        "knowledge_base_id": str(
            payload.knowledge_base_id
        ),
    }

    def commit_audit(
        *,
        outcome: str,
        details: dict[str, object] | None = None,
    ) -> None:
        audit_service.record(
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            knowledge_base_id=(
                payload.knowledge_base_id
            ),
            action="qa.queried",
            resource_type="knowledge_base",
            resource_id=payload.knowledge_base_id,
            outcome=outcome,
            request_id=request_id,
            details=details,
        )

    concurrency_lease: (
        ConcurrencyLease | None
    ) = None

    try:
        authorization = AuthorizationService(session)

        scope = (
            authorization.require_retrieval_scope(
                principal=principal,
                knowledge_base_id=(
                    payload.knowledge_base_id
                ),
            )
        )

        # 先确认知识库访问范围，再计入租户限流窗口并申请并发槽位。
        decision = rate_limiter.consume(
            tenant_id=principal.tenant_id,
            resource="qa",
            limit=(
                request.app.state.settings
                .qa_rate_limit_requests
            ),
            window_seconds=(
                request.app.state.settings
                .qa_rate_limit_window_seconds
            ),
        )

        if not decision.allowed:
            raise TenantRateLimitExceeded(
                decision
            )

        for header, value in (
            rate_limit_headers(decision).items()
        ):
            response.headers[header] = value

        concurrency_decision = (
            concurrency_limiter.acquire(
                tenant_id=principal.tenant_id,
                resource="qa",
                limit=(
                    request.app.state.settings
                    .qa_max_concurrent_requests_per_tenant
                ),
                lease_seconds=(
                    request.app.state.settings
                    .qa_concurrency_lease_seconds
                ),
            )
        )

        if not concurrency_decision.allowed:
            raise TenantConcurrencyExceeded(
                concurrency_decision
            )

        concurrency_lease = (
            concurrency_decision.lease
        )

        if concurrency_lease is None:
            raise ConcurrencyLimiterUnavailable(
                "并发限制服务未返回有效租约。"
            )

        for header, value in (
            concurrency_headers(
                concurrency_decision
            ).items()
        ):
            response.headers[header] = value

        run_fields = {}
        check_shared = refresh_shared_library(request, principal.tenant_id, scope.knowledge_base_ids)

        # 多轮会话暂缓提交消息，由这里一并提交会话轮次、快照和成功审计。
        def record_answer_success(result):
            check_lease()
            if check_shared is not None:
                try:
                    check_shared()
                except HTTPException:
                    session.rollback()
                    raise
            if getattr(request.app.state.settings, "qa_snapshots_enabled", False):
                try:
                    run = save_run(session, run_id=UUID(request_id), request_id=request_id,
                        principal=principal, scope=scope, question=payload.question, result=result,
                        capture=observation, settings=request.app.state.settings, conversation_id=payload.conversation_id,
                        model_usage=usage.events)
                    run_fields.update(run_id=run.id, snapshot_status=run.snapshot_status)
                except Exception as exc:  # noqa: BLE001 - 快照失败不影响已完成的问答。
                    logger.warning(event_message("qa.snapshot_failed", **common_fields, error_type=type(exc).__name__))
                    run_fields.update(snapshot_status="unavailable")
            commit_audit(outcome="success", details={
                "answerable": result.answerable, "citation_count": len(result.citations),
                "scope_mode": "all_accessible" if scope.knowledge_base_id is None else "single",
                "knowledge_base_ids": sorted(map(str, scope.knowledge_base_ids)),
            })
            if run_fields:
                QA_SNAPSHOTS.labels(run_fields["snapshot_status"]).inc()

        conversation_fields = {}
        with (
            maintain_concurrency_lease(
                concurrency_limiter, concurrency_lease,
                lease_seconds=request.app.state.settings.qa_concurrency_lease_seconds,
            ) as check_lease,
            usage_context(
                scope=scope, session=session, settings=request.app.state.settings,
                request_id=request_id, actor_user_id=principal.user_id,
                actor_external_subject=principal.external_subject,
                conversation_id=payload.conversation_id,
            ) as usage,
            capture_snapshot(
                scope, payload.question,
                enabled=getattr(request.app.state.settings, "qa_snapshots_enabled", False),
            ) as observation,
        ):
            if payload.conversation_id is not None:
                result, context_ms = request.app.state.conversation_answer_service.answer(
                    payload.question, conversation_id=payload.conversation_id,
                    principal=principal, scope=scope, session=session, commit_success=record_answer_success,
                )
                conversation_fields = {
                    "conversation_id": payload.conversation_id,
                    "conversation_context_ms": context_ms,
                }
            else:
                result = answer_service.answer(payload.question, scope=scope, session=session)
                record_answer_success(result)

        timing_fields = (
            result.timings.model_dump()
            if result.timings is not None
            else {}
        )

        logger.info(
            event_message(
                "qa.completed",
                **common_fields,
                status_code=200,
                answerable=result.answerable,
                citation_count=len(result.citations),
                **timing_fields,
            )
        )
        record_qa_request(
            outcome="completed",
            answerable=result.answerable,
            duration_seconds=(
                perf_counter() - started
            ),
            timings=result.timings,
        )

        return KnowledgeQuestionResponse(
            **result.model_dump(), **conversation_fields, **run_fields
        )

    except (ConversationNotFound, ConversationBusy) as exc:
        missing = isinstance(exc, ConversationNotFound)
        commit_audit(outcome="denied" if missing else "invalid")
        record_qa_request(
            outcome="denied" if missing else "invalid", answerable=None,
            duration_seconds=perf_counter() - started,
        )
        raise HTTPException(
            status_code=404 if missing else 409, detail=str(exc),
            headers={"X-Request-ID": request_id},
        ) from exc

    except TenantRateLimitExceeded as exc:
        decision = exc.decision

        commit_audit(
            outcome="denied",
            details={
                "reason": "rate_limited",
                "limit": decision.limit,
                "window_seconds": (
                    request.app.state.settings
                    .qa_rate_limit_window_seconds
                ),
            },
        )

        record_qa_request(
            outcome="rate_limited",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )

        logger.warning(
            event_message(
                "qa.rate_limited",
                **common_fields,
                status_code=429,
                limit=decision.limit,
                retry_after_seconds=(
                    decision.reset_after_seconds
                ),
            )
        )

        headers = rate_limit_headers(decision)
        headers["Retry-After"] = str(
            decision.reset_after_seconds
        )
        headers["X-Request-ID"] = request_id

        raise HTTPException(
            status_code=(
                status.HTTP_429_TOO_MANY_REQUESTS
            ),
            detail=(
                "该租户的问答请求过于频繁，"
                "请稍后重试。"
            ),
            headers=headers,
        ) from exc

    except RateLimiterUnavailable as exc:
        commit_audit(
            outcome="failed",
            details={
                "reason": "rate_limiter_unavailable",
            },
        )

        record_qa_request(
            outcome="rate_limiter_unavailable",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )

        logger.error(
            event_message(
                "qa.rate_limiter_unavailable",
                **common_fields,
                status_code=503,
            )
        )

        raise HTTPException(
            status_code=(
                status.HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail="请求治理服务暂时不可用。",
            headers={
                "X-Request-ID": request_id,
            },
        ) from exc

    except AuthorizationDenied as exc:
        if payload.conversation_id is not None:
            invalidate_owned_context(session, principal, payload.knowledge_base_id, payload.conversation_id)
        commit_audit(outcome="denied")
        record_qa_request(
            outcome="denied",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )
        logger.warning(
            event_message(
                "qa.denied",
                **common_fields,
                status_code=403,
            )
        )

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            headers={
                "X-Request-ID": request_id,
            },
        ) from exc

    except ValueError as exc:
        commit_audit(outcome="invalid")
        record_qa_request(
            outcome="invalid",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )
        logger.warning(
            event_message(
                "qa.invalid",
                **common_fields,
                status_code=422,
            )
        )

        raise HTTPException(
            status_code=422,
            detail=str(exc),
            headers={
                "X-Request-ID": request_id,
            },
        ) from exc

    except TenantConcurrencyExceeded as exc:
        decision = exc.decision

        commit_audit(
            outcome="denied",
            details={
                "reason": "concurrency_limited",
                "limit": decision.limit,
                "active": decision.active,
            },
        )

        record_qa_request(
            outcome="concurrency_limited",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )

        logger.warning(
            event_message(
                "qa.concurrency_limited",
                **common_fields,
                status_code=429,
                limit=decision.limit,
                active=decision.active,
                retry_after_seconds=(
                    decision.retry_after_seconds
                ),
            )
        )

        headers = concurrency_headers(decision)
        headers["Retry-After"] = str(
            max(
                decision.retry_after_seconds,
                1,
            )
        )
        headers["X-Request-ID"] = request_id

        raise HTTPException(
            status_code=(
                status.HTTP_429_TOO_MANY_REQUESTS
            ),
            detail=(
                "该租户当前正在处理的问答请求"
                "过多，请稍后重试。"
            ),
            headers=headers,
        ) from exc

    except ConcurrencyLimiterUnavailable as exc:
        commit_audit(
            outcome="failed",
            details={
                "reason": (
                    "concurrency_limiter_unavailable"
                ),
            },
        )

        record_qa_request(
            outcome=(
                "concurrency_limiter_unavailable"
            ),
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )

        logger.error(
            event_message(
                "qa.concurrency_limiter_unavailable",
                **common_fields,
                status_code=503,
            )
        )

        raise HTTPException(
            status_code=(
                status.HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail="并发治理服务暂时不可用。",
            headers={
                "X-Request-ID": request_id,
            },
        ) from exc

    except HTTPException:
        raise
    except Exception as exc:
        try:
            commit_audit(
                outcome="failed",
                details={
                    "error_type": type(exc).__name__,
                },
            )
        except Exception:
            logger.exception(
                "问答失败审计事件写入失败，request_id=%s",
                request_id,
            )
        record_qa_request(
            outcome="failed",
            answerable=None,
            duration_seconds=(
                perf_counter() - started
            ),
        )
        logger.exception(
            event_message(
                "qa.failed",
                **common_fields,
                status_code=503,
                error_type=type(exc).__name__,
            )
        )

        raise HTTPException(
            status_code=503,
            detail="知识库问答服务暂时不可用。",
            headers={
                "X-Request-ID": request_id,
            },
        ) from exc

    finally:
        if concurrency_lease is not None:
            try:
                concurrency_limiter.release(
                    concurrency_lease
                )
            except ConcurrencyLimiterUnavailable:
                logger.exception(
                    event_message(
                        "qa.concurrency_release_failed",
                        **common_fields,
                    )
                )
