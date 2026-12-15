"""Search and analysis endpoints. All new searches share the tenant rate limit."""

from time import monotonic
from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
)
from sqlalchemy import and_, func, select, tuple_

from ..analysis.comparison import COMPARE_LIMIT, execute_comparison
from ..analysis.graph import run_analysis
from ..analysis.history import read_query_trace, save_query_trace
from ..analysis.query_plan import QueryPlanError, parse_comparison
from ..contracts.records import matching_contracts
from ..contracts.schemas import (
    AnalysisRequest,
    ContractCompare,
)
from ..core.dependencies import Database, Identity
from ..core.tenant_rate_limiter import RateLimiterUnavailable
from ..db.contracts import (
    Contract,
    ContractChunk,
    ContractVersion,
)
from ..retrieval.context import chunk_source
from ..security.authorization import AuthorizationService
from . import API_PREFIX

router = APIRouter(prefix=API_PREFIX)


def _check_search_request(payload, request, identity):
    if payload.version_id and (not payload.contract_ids or len(payload.contract_ids) != 1):
        raise HTTPException(422, "指定历史版本时请选择一份合同。")
    limiter = request.app.state.rate_limiter
    if limiter is not None:
        try:
            quota = limiter.consume(
                tenant_id=identity.tenant_id, resource="comparison", limit=30, window_seconds=60
            )
        except RateLimiterUnavailable as exc:
            raise HTTPException(503, "查询限流暂不可用。") from exc
        if not quota.allowed:
            raise HTTPException(429, "查询过于频繁。", headers={"Retry-After": str(quota.reset_after_seconds)})


@router.post("/contracts/full-text")
def full_text(payload: ContractCompare, request: Request, database: Database, identity: Identity):
    """Literal chunk hits. Neighbors explain a hit but do not count as matches."""
    started = monotonic()
    _check_search_request(payload, request, identity)
    if "\x00" in payload.question:
        raise HTTPException(422, "检索词包含无效字符。")
    authorization = AuthorizationService(database)
    scope = authorization.list_readable_knowledge_base_ids(principal=identity)
    versions = matching_contracts(
        database, identity, payload, ids=payload.contract_ids, version_id=payload.version_id, scope=scope
    ).where(ContractVersion.state == "ready")
    if payload.version_id and database.execute(versions).first() is None:
        raise HTTPException(404, "没有可检索的指定版本。")
    hits = (
        versions.add_columns(ContractChunk)
        .join_from(
            ContractVersion,
            ContractChunk,
            and_(
                ContractChunk.tenant_id == ContractVersion.tenant_id,
                ContractChunk.knowledge_base_id == ContractVersion.knowledge_base_id,
                ContractChunk.version_id == ContractVersion.id,
            ),
        )
        .where(ContractChunk.text.icontains(payload.question, autoescape=True))
    )
    count = database.execute(select(func.count()).select_from(hits.subquery())).scalar_one()
    page = database.execute(
        hits.order_by(Contract.created_at.desc(), Contract.id, ContractChunk.ordinal)
        .offset(payload.offset)
        .limit(COMPARE_LIMIT)
    ).all()
    # Batch both neighbors in one read, constrained by the authorized hit tuples.
    keys = {
        (hit.tenant_id, hit.knowledge_base_id, hit.version_id, hit.ordinal + delta)
        for _, _, hit in page
        for delta in (-1, 1)
    }
    neighbors = select(ContractChunk).where(
        tuple_(
            ContractChunk.tenant_id,
            ContractChunk.knowledge_base_id,
            ContractChunk.version_id,
            ContractChunk.ordinal,
        ).in_(keys)
    )
    by_position = (
        {(chunk.version_id, chunk.ordinal): chunk for chunk in database.scalars(neighbors)} if keys else {}
    )
    rows, candidates, citations = [], [], []
    for contract, version, hit in page:
        context = []
        for delta in (-1, 1):
            chunk = by_position.get((hit.version_id, hit.ordinal + delta))
            if (
                chunk is not None
                and chunk.page == hit.page
                and chunk.source_kind == hit.source_kind
                and chunk.source_anchor == hit.source_anchor
                and (hit.page is not None or hit.source_anchor)
            ):
                context.append(chunk)
        ref = chunk_source(hit)
        extra = [
            {**chunk_source(chunk), "position": "before" if chunk.ordinal < hit.ordinal else "after"}
            for chunk in context
        ]
        rows.append(
            {
                "contract_id": contract.id,
                "title": contract.title,
                "version_id": version.id,
                "version": version.number,
                "status": "evidence",
                "evidence": [ref],
                "context": extra,
            }
        )
        candidates.append((contract, version))
        citations.append({"topic": "full_text", "status": "evidence", "evidence": [ref], "context": extra})
    if not scope <= authorization.list_readable_knowledge_base_ids(principal=identity):
        raise HTTPException(404, "合同访问范围已变化，请重新查询。")
    trace_id = save_query_trace(
        database,
        identity,
        payload.question,
        ["full_text"],
        "full_text",
        candidates,
        [citations],
        count,
        payload.offset,
        round((monotonic() - started) * 1000),
        scope=scope,
    )
    next_offset = payload.offset + len(rows)
    more = bool(rows and next_offset < count)
    return {
        "scope": {"mode": "full_text"},
        "count": count,
        "rows": rows,
        "trace_id": trace_id,
        "truncated": more,
        "next_offset": next_offset if more else None,
        "analysis_mode": "extractive",
    }


@router.post("/contracts/compare")
def compare(payload: ContractCompare, request: Request, database: Database, identity: Identity):
    started = monotonic()
    try:
        plan = parse_comparison(payload.question, default_currency=payload.currency)
    except QueryPlanError as exc:
        raise HTTPException(422, str(exc)) from exc
    _check_search_request(payload, request, identity)
    return execute_comparison(payload, request, database, identity, plan, started)


@router.post("/contracts/analyze")
def analyze(payload: AnalysisRequest, request: Request, database: Database, identity: Identity):
    _check_search_request(payload, request, identity)
    return run_analysis(payload, request, database, identity)


@router.get("/contract-query-traces/{trace_id}")
def query_trace(trace_id: UUID, database: Database, identity: Identity):
    return read_query_trace(trace_id, database, identity)
