from hashlib import sha256
from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db.dependencies import get_database_session
from ..db.models import KnowledgeBase
from ..governance.tenant_rate_limiter import RateLimiterUnavailable
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService
from ..security.dependencies import get_current_principal
from ..security.principal import Principal
from .amendments import amendments_for_comparison
from .amendments import router as amendments_router
from .cache import cache_identity, version_key
from .evidence import clause_excerpt
from .models import (
    Contract,
    ContractAudit,
    ContractChunk,
    ContractExtraction,
    ContractFieldReview,
    ContractOutbox,
    ContractQueryTrace,
    ContractTask,
    ContractVersion,
    select_version_chunks,
)
from .objects import ObjectUnavailable, verified_local
from .query_plan import QueryPlanError, parse_comparison
from .schemas import (
    AnalysisRequest,
    ContractCompare,
    ContractCreate,
    ContractEdit,
    ContractFields,
    ContractListFilters,
    FieldReview,
    Kind,
    Number,
    OcrReview,
)
from .search import find_evidence
from .storage import InvalidContractFile, store_original
from .structured import EXTRACTION_VERSION, extract_structured
from .terms import ClauseReview, filter_terms, read_reviews
from .version_diff import VersionDiffError, compare_versions
from .worker import (
    InvalidOcrReview,
    OcrReviewUnavailable,
    ocr_review_pages,
    retry_task,
    review_ocr_version,
)

router = APIRouter(prefix="/api")
Database = Annotated[Session, Depends(get_database_session)]
Identity = Annotated[Principal, Depends(get_current_principal)]
_COMPARE_LIMIT = 20
_RERANK_WINDOW_SECONDS = 6.0
_FILE_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _permission(database, identity, library_id, required="viewer"):
    permission = AuthorizationService(database).get_permission(
        principal=identity, knowledge_base_id=library_id,
    )
    if PERMISSION_LEVELS.get(permission or "", 0) < PERMISSION_LEVELS[required]:
        raise HTTPException(404, "该资源不存在或无权访问。")
    return permission


def _contract(database, identity, contract_id, required="viewer", *, lock=False):
    statement = select(Contract).where(Contract.id == contract_id, Contract.tenant_id == identity.tenant_id)
    record = database.scalar(statement.with_for_update().execution_options(populate_existing=True) if lock else statement)
    if record is None:
        raise HTTPException(404, "合同不存在或无权访问。")
    _permission(database, identity, record.knowledge_base_id, required)
    return record


def _version(database, record, version_id, *, lock=False):
    statement = select(ContractVersion).where(
        ContractVersion.contract_id == record.id, ContractVersion.id == version_id,
        ContractVersion.tenant_id == record.tenant_id, ContractVersion.knowledge_base_id == record.knowledge_base_id,
    )
    result = database.scalar(statement.with_for_update().execution_options(populate_existing=True) if lock else statement)
    if result is None:
        raise HTTPException(404, "版本不存在。")
    return result


def _audit(database, identity, record, action, version_id=None):
    database.add(ContractAudit(tenant_id=identity.tenant_id, actor_id=identity.user_id,
                               contract_id=record.id, version_id=version_id, action=action))


def _fields(version):
    return {
        "party_a": version.party_a if version else None,
        "party_b": version.party_b if version else None,
        "amount": str(version.amount) if version and version.amount is not None else None,
        "currency": version.currency if version else None,
        "signed_on": version.signed_on if version else None,
        "expires_on": version.expires_on if version else None,
    }


def _record_response(record, version=None):
    return {"id": record.id, "library_id": record.knowledge_base_id, "number": record.number,
            "title": record.title, "kind": record.kind, "current_version_id": record.current_version_id,
            "current_version_no": record.current_version_no, "latest_version_no": record.latest_version_no,
            **_fields(version)}


def _task_response(task):
    if task is None:
        return None
    return {"id": task.id, "version_id": task.version_id, "status": task.status,
            "stage": task.stage, "attempts": task.attempts, "last_error": task.last_error}


def _version_response(version, task):
    return {"id": version.id, "number": version.number, "filename": version.filename,
            "state": version.state, "created_at": version.created_at,
            "file_format": version.file_format, "ocr_reviewed_at": version.reviewed_at,
            "field_evidence": version.field_evidence, "task": _task_response(task), **_fields(version)}


def _validate_fields(fields):
    if fields["amount"] is not None and fields["currency"] is None:
        raise HTTPException(422, "请同时填写金额和币种。")
    if fields["signed_on"] and fields["expires_on"] and fields["signed_on"] > fields["expires_on"]:
        raise HTTPException(422, "到期日应在签署日当天或之后。")


def _matching_contracts(database, identity, filters, *, ids=None, version_id=None, scope=None,
                        minimum_inclusive=True, maximum_amount=None, maximum_inclusive=True):
    if (filters.minimum_amount is not None or maximum_amount is not None) and not filters.currency:
        raise HTTPException(422, "按金额筛选时需要指定币种。")
    if filters.expires_from and filters.expires_to and filters.expires_from > filters.expires_to:
        raise HTTPException(422, "到期日筛选起点应早于或等于终点。")
    if scope is None:
        scope = AuthorizationService(database).list_readable_knowledge_base_ids(principal=identity)
    conditions = [Contract.tenant_id == identity.tenant_id, Contract.knowledge_base_id.in_(scope)]
    if filters.kind is not None:
        conditions.append(Contract.kind == filters.kind)
    if filters.library_id is not None:
        conditions.append(Contract.knowledge_base_id == filters.library_id)
    if ids is not None:
        conditions.append(Contract.id.in_(ids))
    if version_id is not None:
        conditions.append(ContractVersion.id == version_id)
    if filters.party:
        normalized = _normalize_party(filters.party)
        conditions.append(or_(*(func.lower(func.replace(column, " ", "")) == normalized
                                for column in (ContractVersion.party_a, ContractVersion.party_b))))
    if filters.minimum_amount is not None:
        amount = ContractVersion.amount
        conditions.append(amount >= filters.minimum_amount if minimum_inclusive else amount > filters.minimum_amount)
    if maximum_amount is not None:
        amount = ContractVersion.amount
        conditions.append(amount <= maximum_amount if maximum_inclusive else amount < maximum_amount)
    for value, predicate in (
        (filters.currency, ContractVersion.currency == filters.currency),
        (filters.expires_from, ContractVersion.expires_on >= filters.expires_from
         if filters.expires_from is not None else None),
        (filters.expires_to, ContractVersion.expires_on <= filters.expires_to
         if filters.expires_to is not None else None),
    ):
        if value is not None:
            conditions.append(predicate)
    return select(Contract, ContractVersion).outerjoin(ContractVersion, and_(
        ContractVersion.contract_id == Contract.id,
        ContractVersion.tenant_id == Contract.tenant_id,
        ContractVersion.knowledge_base_id == Contract.knowledge_base_id,
        ContractVersion.id == (version_id if version_id is not None else Contract.current_version_id),
    )).where(*conditions)


def _normalize_party(party):
    return "".join(party.split()).casefold()


@router.get("/contract-libraries")
def libraries(database: Database, identity: Identity):
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    rows = database.scalars(select(KnowledgeBase).where(
        KnowledgeBase.id.in_(permissions), KnowledgeBase.tenant_id == identity.tenant_id,
    ).order_by(KnowledgeBase.name)).all()
    return [{"id": row.id, "name": row.name, "permission": permissions[row.id]} for row in rows]


@router.get("/contracts")
def list_contracts(filters: Annotated[ContractListFilters, Query()], database: Database, identity: Identity):
    matching = _matching_contracts(database, identity, filters)
    if filters.number is not None:
        matching = matching.where(Contract.number == filters.number)
    total = database.scalar(select(func.count()).select_from(matching.subquery()))
    page = database.execute(matching.order_by(Contract.created_at.desc(), Contract.id)
                            .offset(filters.offset).limit(filters.limit)).all()
    return {"items": [_record_response(contract, version) for contract, version in page], "total": total}


@router.post("/contracts", status_code=201)
def create_contract(payload: ContractCreate, database: Database, identity: Identity):
    _permission(database, identity, payload.library_id, "editor")
    record = Contract(id=uuid4(), tenant_id=identity.tenant_id, knowledge_base_id=payload.library_id,
                      number=payload.number, title=payload.title, kind=payload.kind)
    database.add(record)
    try:
        database.flush()
        _audit(database, identity, record, "contract.created")
        database.commit()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "合同编号已存在或授权库已变化。") from exc
    return _record_response(record)


def _comparison_filters(payload, plan):
    if payload.party and plan.party and _normalize_party(payload.party) != _normalize_party(plan.party):
        raise HTTPException(422, "问题中的合同对方与筛选条件不同。")
    if payload.currency and plan.currency and payload.currency != plan.currency:
        raise HTTPException(422, "问题中的币种与筛选条件不同。")

    minimum = max((value for value in (payload.minimum_amount, plan.minimum_amount) if value is not None), default=None)
    minimum_inclusive = minimum != plan.minimum_amount or plan.minimum_inclusive
    maximum = plan.maximum_amount
    if minimum is not None and maximum is not None and (
        minimum > maximum or (minimum == maximum and not (minimum_inclusive and plan.maximum_inclusive))
    ):
        raise HTTPException(422, "问题与筛选条件的金额范围没有交集。")
    effective = payload.model_copy(update={
        "party": payload.party or plan.party,
        "currency": payload.currency or plan.currency,
        "minimum_amount": minimum,
        "expires_from": max((value for value in (payload.expires_from, plan.expires_from) if value), default=None),
        "expires_to": min((value for value in (payload.expires_to, plan.expires_to) if value), default=None),
    })
    filters = effective.model_dump(mode="json", exclude_none=True, include={
        "library_id", "party", "currency", "minimum_amount", "expires_from", "expires_to", "kind",
    })
    if minimum is not None:
        filters["minimum_inclusive"] = minimum_inclusive
    if maximum is not None:
        filters.update(maximum_amount=str(maximum), maximum_inclusive=plan.maximum_inclusive)
    return effective, minimum_inclusive, filters


def _comparison_quotes(database, request, identity, candidates, topic, question, *, indexed, query_vector,
                       rerank_until, extractions, prefix):
    cache = request.app.state.contract_cache
    vectors = request.app.state.contract_vectors
    reranker = request.app.state.contract_reranker
    selected = []
    for contract, version in candidates:
        ready = version is not None and version.state == "ready"
        evidence = []
        vector_hits = []
        if version is not None and ready:
            generation = vectors.generation(version) if query_vector is not None and version.id in indexed else None
            source_quotes = None
            if topic in {"payment", "breach"} and version.id in extractions:
                source_quotes = {}
                for clause in extractions[version.id]["clauses"]:
                    if clause["topic"] == topic:
                        source = clause["source"]
                        source_quotes.setdefault(source["chunk_id"], []).append(source["text"])
            ranker = reranker if monotonic() < rerank_until else None
            key = ("clause-candidates-v2", version_key(prefix, version), EXTRACTION_VERSION, question, topic, generation,
                   bool(source_quotes is not None), bool(ranker), getattr(ranker, "model", None))
            cached = cache.get("query", key)
            if cached is not None:
                evidence = cached["evidence"]
                vector_hits.append(cached["hits"])
            else:
                evidence = find_evidence(
                    database, version, question, topic=topic,
                    query_vector=query_vector if generation is not None else None,
                    vector_store=vectors.vector_store if generation is not None else None,
                    vector_generation=generation, vector_observer=vector_hits.append,
                    reranker=ranker,
                    source_quotes=source_quotes,
                )
                if evidence and (generation is None or sum(vector_hits)):
                    cache.put("query", key, {"evidence": evidence, "hits": sum(vector_hits)})
        excerpt = clause_excerpt(evidence, topic=topic)
        if excerpt is None and evidence and topic in {"payment", "breach"} and version is not None and version.id in extractions:
            excerpt = {"chunk_id": evidence[0]["chunk_id"], "text": evidence[0]["text"].partition("\n…\n")[0]}
        selected.append({"contract_id": contract.id, "topic": topic,
                         "status": "evidence" if evidence else "insufficient_evidence" if ready else "not_ready",
                         "retrieval_mode": "hybrid" if sum(vector_hits) else "lexical" if ready else "none",
                         "evidence": evidence, "summary": excerpt})
    amendments = amendments_for_comparison(database, identity, candidates, topic)
    for item in selected:
        request.app.state.telemetry.search.labels(topic, item["retrieval_mode"], item["status"]).inc()
        item["amendments"] = amendments.get(item["contract_id"], [])
    return selected


def _save_query_trace(database, identity, question, topics, mode, candidates, findings, count, offset, elapsed_ms, extra=None, *, scope):
    entries = []
    for index, (contract, version) in enumerate(candidates):
        entries.append({"library_id": str(contract.knowledge_base_id), "contract_id": str(contract.id),
                        "version_id": str(version.id) if version else None, "results": [
                            {"topic": items[index]["topic"], "status": items[index]["status"], "citations": [
                                {key: reference[key] for key in ("chunk_id", "page", "source_kind", "source_anchor")
                                 if key in reference}
                                for reference in items[index]["evidence"]
                            ], **({"context_chunk_ids": [item["chunk_id"] for item in items[index]["context"]]}
                                  if items[index].get("context") else {})} for items in findings
                        ]})
    details = {"offset": offset, "topics": list(topics), "contracts": entries, **(extra or {})}
    # A count/total can include other libraries beyond the retrieved page.
    if count > len(entries) or not entries:
        required = set(details.get("also_requires", ()))
        details["also_requires"] = sorted(required | {str(key) for key in scope})
        details["complete_scope"] = True
    trace = ContractQueryTrace(id=uuid4(), tenant_id=identity.tenant_id, actor_id=identity.user_id,
                               question_sha256=sha256(question.encode("utf-8")).hexdigest(), mode=mode,
                               result_count=count, elapsed_ms=elapsed_ms,
                               details=details)
    database.add(trace)
    database.commit()
    return trace.id


def _check_search_request(payload, request, identity):
    if payload.version_id and (not payload.contract_ids or len(payload.contract_ids) != 1):
        raise HTTPException(422, "指定历史版本时请选择一份合同。")
    limiter = request.app.state.rate_limiter
    if limiter is not None:
        try:
            quota = limiter.consume(tenant_id=identity.tenant_id, resource="comparison", limit=30, window_seconds=60)
        except RateLimiterUnavailable as exc:
            raise HTTPException(503, "查询限流暂不可用。") from exc
        if not quota.allowed:
            raise HTTPException(429, "查询过于频繁。", headers={"Retry-After": str(quota.reset_after_seconds)})


def _fulltext_source(chunk):
    return {"chunk_id": chunk.id, "text": chunk.text, "page": chunk.page,
            "source_kind": chunk.source_kind, "source_anchor": chunk.source_anchor}


def parent_chunks(database, version, chunk_id, *, parts=None):
    """Rebuild the same physical page or contiguous DOCX section, never another version."""
    if parts is None:
        parts = list(database.scalars(select_version_chunks(version)))
    index = next((i for i, p in enumerate(parts) if p.id == chunk_id), None)
    if index is None:
        raise HTTPException(404, "无权读取或原文位置不存在。")
    hit = parts[index]
    def key(chunk):
        if chunk.page is not None:
            return ("page", chunk.page)
        anchor = chunk.source_anchor or {}
        if anchor.get("section"):
            return ("section", anchor["section"])
        if anchor.get("kind") == "table_row":
            return ("table", anchor["table"])
        if anchor.get("paragraph"):
            return ("paragraph", anchor["paragraph"])
        return ("chunk", chunk.id)
    boundary = key(hit)
    start, stop = index, index + 1
    while start > 0 and key(parts[start-1]) == boundary:
        start -= 1
    while stop < len(parts) and key(parts[stop]) == boundary:
        stop += 1
    return boundary[0], parts[start:stop]


@router.get("/contracts/{contract_id}/versions/{version_id}/context/{chunk_id}")
def get_context(contract_id: UUID, version_id: UUID, chunk_id: str, database: Database, identity: Identity,
                offset: Annotated[int, Query(ge=0)] = 0):
    record = _contract(database, identity, contract_id)
    version = _version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(404, "该版本尚未发布。")
    kind, parts = parent_chunks(database, version, chunk_id)
    _permission(database, identity, record.knowledge_base_id)
    end = offset + 40
    return {"contract_id": record.id, "version_id": version.id, "kind": kind, "count": len(parts),
            "items": [{**_fulltext_source(part), "matched": part.id == chunk_id} for part in parts[offset:end]],
            "next_offset": end if end < len(parts) else None}


@router.post("/contracts/full-text")
def full_text(payload: ContractCompare, request: Request, database: Database, identity: Identity):
    """Literal chunk hits. Neighbors explain a hit but do not count as matches."""
    started = monotonic()
    _check_search_request(payload, request, identity)
    if "\x00" in payload.question:
        raise HTTPException(422, "检索词包含无效字符。")
    authorization = AuthorizationService(database)
    scope = authorization.list_readable_knowledge_base_ids(principal=identity)
    versions = _matching_contracts(database, identity, payload, ids=payload.contract_ids,
                                   version_id=payload.version_id, scope=scope).where(ContractVersion.state == "ready")
    if payload.version_id and database.execute(versions).first() is None:
        raise HTTPException(404, "没有可检索的指定版本。")
    hits = versions.add_columns(ContractChunk).join_from(ContractVersion, ContractChunk, and_(
        ContractChunk.tenant_id == ContractVersion.tenant_id,
        ContractChunk.knowledge_base_id == ContractVersion.knowledge_base_id,
        ContractChunk.version_id == ContractVersion.id,
    )).where(ContractChunk.text.icontains(payload.question, autoescape=True))
    count = database.execute(select(func.count()).select_from(hits.subquery())).scalar_one()
    page = database.execute(hits.order_by(Contract.created_at.desc(), Contract.id, ContractChunk.ordinal)
                            .offset(payload.offset).limit(_COMPARE_LIMIT)).all()
    # Batch both neighbors in one read, constrained by the authorized hit tuples.
    keys = {(hit.tenant_id, hit.knowledge_base_id, hit.version_id, hit.ordinal + delta)
            for _, _, hit in page for delta in (-1, 1)}
    neighbors = select(ContractChunk).where(tuple_(
        ContractChunk.tenant_id, ContractChunk.knowledge_base_id, ContractChunk.version_id, ContractChunk.ordinal,
    ).in_(keys))
    by_position = {(chunk.version_id, chunk.ordinal): chunk for chunk in database.scalars(neighbors)} if keys else {}
    rows, candidates, citations = [], [], []
    for contract, version, hit in page:
        context = []
        for delta in (-1, 1):
            chunk = by_position.get((hit.version_id, hit.ordinal + delta))
            if (chunk is not None and chunk.page == hit.page and chunk.source_kind == hit.source_kind
                    and chunk.source_anchor == hit.source_anchor and (hit.page is not None or hit.source_anchor)):
                context.append(chunk)
        ref = _fulltext_source(hit)
        extra = [{**_fulltext_source(chunk), "position": "before" if chunk.ordinal < hit.ordinal else "after"}
                 for chunk in context]
        rows.append({"contract_id": contract.id, "title": contract.title, "version_id": version.id,
                     "version": version.number, "status": "evidence", "evidence": [ref], "context": extra})
        candidates.append((contract, version))
        citations.append({"topic": "full_text", "status": "evidence", "evidence": [ref], "context": extra})
    if not scope <= authorization.list_readable_knowledge_base_ids(principal=identity):
        raise HTTPException(404, "合同访问范围已变化，请重新查询。")
    trace_id = _save_query_trace(database, identity, payload.question, ["full_text"], "full_text",
                                 candidates, [citations], count, payload.offset, round((monotonic() - started) * 1000), scope=scope)
    next_offset = payload.offset + len(rows)
    more = bool(rows and next_offset < count)
    return {"scope": {"mode": "full_text"}, "count": count, "rows": rows, "trace_id": trace_id,
            "truncated": more, "next_offset": next_offset if more else None, "analysis_mode": "extractive"}


@router.post("/contracts/compare")
def compare(payload: ContractCompare, request: Request, database: Database, identity: Identity):
    started = monotonic()
    try:
        plan = parse_comparison(payload.question, default_currency=payload.currency)
    except QueryPlanError as exc:
        raise HTTPException(422, str(exc)) from exc
    _check_search_request(payload, request, identity)
    return execute_comparison(payload, request, database, identity, plan, started)


def comparison_scope(payload, database, identity, plan):
    effective, minimum_inclusive, filters = _comparison_filters(payload, plan)
    authorization = AuthorizationService(database)
    scope = authorization.list_readable_knowledge_base_ids(principal=identity)
    matching = _matching_contracts(database, identity, effective, ids=payload.contract_ids,
                                   version_id=payload.version_id, scope=scope, minimum_inclusive=minimum_inclusive,
                                   maximum_amount=plan.maximum_amount, maximum_inclusive=plan.maximum_inclusive)
    if plan.terms.active():
        if payload.version_id and database.execute(matching).first() is None:
            raise HTTPException(404, "版本不存在或无权访问。")
        filters["reviewed_terms"] = plan.terms.describe()
        authorized = matching.with_only_columns(ContractVersion.id, maintain_column_froms=True).where(
            ContractVersion.state == "ready",
        ).correlate(None)
        matching = filter_terms(matching, plan.terms, authorized)
    return effective, filters, matching, scope


def execute_comparison(payload, request, database, identity, plan, started, *, tools=None):
    effective, filters, matching, scope = comparison_scope(payload, database, identity, plan)
    authorization = AuthorizationService(database)
    count = database.scalar(select(func.count()).select_from(matching.order_by(None).subquery()))
    candidates = database.execute(matching.order_by(Contract.created_at.desc(), Contract.id)
                                  .offset(payload.offset).limit(_COMPARE_LIMIT)).all()
    if payload.version_id and not candidates and not plan.terms.active():
        raise HTTPException(404, "版本不存在或无权访问。")

    vectors = request.app.state.contract_vectors
    indexed = {version.id for _, version in candidates if plan.topics and vectors is not None and version is not None
               and vectors.is_ready(version)}
    prefix = cache_identity(identity, scope)
    cache = request.app.state.contract_cache
    query_vector = None
    if vectors is not None and indexed:
        from openai import OpenAIError

        try:
            key = (prefix, getattr(vectors, "fingerprint", None), payload.question)
            query_vector = cache.get("embedding", key)
            if query_vector is None:
                query_vector = vectors.embed_query(payload.question)
                cache.put("embedding", key, query_vector)
        except (OpenAIError, ValueError):
            request.app.state.query_embedding_failures.inc()
    if not scope <= authorization.list_readable_knowledge_base_ids(principal=identity):
        raise HTTPException(404, "合同访问范围已变化，请重新查询。")
    rerank_until = monotonic() + _RERANK_WINDOW_SECONDS
    def extraction_for(version):
        key = (version_key(prefix, version), EXTRACTION_VERSION)
        value = cache.get("metadata", key)
        if value is None:
            value = _version_extraction(database, version)[1]
            cache.put("metadata", key, value)
        return value
    extractions = {version.id: extraction_for(version) for _, version in candidates
                   if version is not None and version.state == "ready"} if len(plan.topics) > 1 else {}
    findings = [_comparison_quotes(database, request, identity, candidates, topic, payload.question,
                                   indexed=indexed, query_vector=query_vector, rerank_until=rerank_until,
                                   extractions=extractions, prefix=prefix)
                for topic in plan.topics]
    if not scope <= authorization.list_readable_knowledge_base_ids(principal=identity):
        raise HTTPException(404, "合同访问范围已变化，请重新查询。")
    summary = request.app.state.payment_summary
    assisted = False
    if summary is not None:
        summarize_until = monotonic() + _RERANK_WINDOW_SECONDS
        for topic, items in zip(plan.topics, findings, strict=True):
            if monotonic() >= summarize_until:
                break
            options = {"topic": topic} if topic != "payment" else {}
            model_results = summary.select(payload.question, items, **options)
            for item in items:
                if item["contract_id"] in model_results:
                    item["summary"] = model_results[item["contract_id"]]
                    assisted = True
    if summary is not None and not scope <= authorization.list_readable_knowledge_base_ids(principal=identity):
        raise HTTPException(404, "合同访问范围已变化，请重新查询。")

    mode = "comparison" if plan.topics else "directory"
    result_scope = {"party": effective.party, "topic": plan.topics[0]} if len(plan.topics) == 1 else {
        "party": effective.party, "mode": mode, "topics": list(plan.topics), "filters": filters,
    }
    rows = []
    reviewed = read_reviews(database, [v.id for _, v in candidates if v]) if plan.topics else {}
    for index, (contract, version) in enumerate(candidates):
        row = {"contract_id": contract.id, "title": contract.title, "version_id": version.id if version else None,
               "version": version.number if version else None}
        if version and version.id in reviewed:
            row["reviewed_terms"] = [decision for decision in reviewed[version.id].values()
                                     if decision["action"] != "reject" and decision["clause"]["topic"] in plan.topics]
        if len(findings) == 1:
            row.update({key: value for key, value in findings[0][index].items() if key != "topic"})
        elif findings:
            row["topics"] = [{key: value for key, value in items[index].items() if key != "contract_id"}
                             for items in findings]
            if version and version.id in extractions:
                extraction = extractions[version.id]
                for item in row["topics"]:
                    cited = {source["chunk_id"] for source in item["evidence"]}
                    item["clauses"] = [clause for clause in extraction["clauses"]
                                       if clause["topic"] == item["topic"] and clause["source"]["chunk_id"] in cited]
        else:
            row.update(number=contract.number, **_fields(version))
        rows.append(row)
    next_offset = payload.offset + len(rows)
    more = bool(rows and next_offset < count)
    if tools is not None:
        tools.update(candidates=candidates, findings=findings, scope=scope, matching=matching)
        trace_id = None
    else:
        trace_id = _save_query_trace(database, identity, payload.question, plan.topics, mode, candidates, findings,
                                     count, payload.offset, round((monotonic() - started) * 1000), scope=scope)
    return {"count": count, "truncated": more, "next_offset": next_offset if more else None, "rows": rows,
            "scope": result_scope, "filters": filters, "trace_id": trace_id,
            "analysis_mode": "model_assisted" if assisted else "extractive" if findings else "structured"}


@router.post("/contracts/analyze")
def analyze(payload: AnalysisRequest, request: Request, database: Database, identity: Identity):
    from .analysis import run_analysis
    _check_search_request(payload, request, identity)
    return run_analysis(payload, request, database, identity)


def trace_visible(trace, allowed):
    details = trace.details
    # Old truncated traces lack a complete permission snapshot. Fail closed.
    if trace.result_count > len(details["contracts"]) and not details.get("complete_scope"):
        return False
    required = {UUID(item["library_id"]) for item in details["contracts"]}
    required.update(UUID(key) for key in details.get("also_requires", []))
    return bool(allowed) and required <= allowed


@router.get("/contract-query-traces/{trace_id}")
def query_trace(trace_id: UUID, database: Database, identity: Identity):
    trace = database.scalar(select(ContractQueryTrace).where(
        ContractQueryTrace.id == trace_id, ContractQueryTrace.tenant_id == identity.tenant_id,
        ContractQueryTrace.actor_id == identity.user_id,
    ))
    if trace is None or not trace_visible(trace, AuthorizationService(database).list_readable_knowledge_base_ids(
            principal=identity)):
        raise HTTPException(404, "查询记录不存在或无权访问。")
    return {"id": trace.id, "mode": trace.mode, "result_count": trace.result_count, "elapsed_ms": trace.elapsed_ms,
            "created_at": trace.created_at, **trace.details}


@router.get("/contracts/{contract_id}")
def detail(contract_id: UUID, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id)
    permission = _permission(database, identity, record.knowledge_base_id)
    versions = select(ContractVersion, ContractTask).outerjoin(
        ContractTask, ContractTask.version_id == ContractVersion.id,
    ).where(ContractVersion.contract_id == record.id, ContractVersion.tenant_id == record.tenant_id,
            ContractVersion.knowledge_base_id == record.knowledge_base_id,
    )
    if PERMISSION_LEVELS.get(permission or "", 0) < PERMISSION_LEVELS["editor"]:
        versions = versions.where(ContractVersion.state == "ready")
    rows = database.execute(versions.order_by(ContractVersion.number.desc())).all()
    current = next((version for version, _ in rows if version.id == record.current_version_id), None)
    return {**_record_response(record, current), "versions": [_version_response(*entry) for entry in rows]}


@router.get("/contracts/{contract_id}/version-diff")
def version_diff(contract_id: UUID, old_version_id: UUID, new_version_id: UUID,
                 database: Database, identity: Identity):
    record = _contract(database, identity, contract_id)
    old = _version(database, record, old_version_id)
    new = _version(database, record, new_version_id)
    if old.state != "ready" or new.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    try:
        result = compare_versions(database, old, new)
    except VersionDiffError as exc:
        raise HTTPException(422, str(exc)) from exc
    _permission(database, identity, record.knowledge_base_id)
    return result


@router.patch("/contracts/{contract_id}")
def edit(contract_id: UUID, payload: ContractEdit, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor", lock=True)
    record.title, record.kind = payload.title, payload.kind
    _audit(database, identity, record, "contract.edited")
    current = _version(database, record, record.current_version_id) if record.current_version_id else None
    database.commit()
    return _record_response(record, current)


@router.post("/contracts/{contract_id}/versions", status_code=202)
def upload(contract_id: UUID, request: Request, database: Database, identity: Identity,
           file: Annotated[UploadFile, File()], fields: Annotated[str, Form()] = "{}"):
    _contract(database, identity, contract_id, "editor")
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    stem, separator, file_format = filename.lower().rpartition(".")
    if (not stem or not separator or file_format not in _FILE_TYPES or len(filename) > 240
            or any(ord(char) < 32 for char in filename)):
        raise HTTPException(422, "请选择有效的 PDF 或 DOCX 文件。")
    try:
        version_fields = ContractFields.model_validate_json(fields).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "版本字段格式有误。") from exc
    _validate_fields(version_fields)
    settings = request.app.state.settings
    try:
        key, digest, size = store_original(settings.storage_root, file.file, settings.max_upload_bytes,
                                           file_format=file_format)
    except InvalidContractFile as exc:
        raise HTTPException(422, str(exc)) from exc

    record = _contract(database, identity, contract_id, "editor", lock=True)
    prior = database.scalar(select(ContractVersion).where(
        ContractVersion.contract_id == record.id, ContractVersion.tenant_id == record.tenant_id,
        ContractVersion.sha256 == digest,
    ))
    if prior is not None:
        (settings.storage_root / key).unlink(missing_ok=True)
        return _version_response(prior, database.scalar(select(ContractTask).where(ContractTask.version_id == prior.id)))

    record.latest_version_no += 1
    version = ContractVersion(id=uuid4(), contract_id=record.id, tenant_id=record.tenant_id,
                              knowledge_base_id=record.knowledge_base_id, number=record.latest_version_no,
                              filename=filename, file_format=file_format, object_key=key,
                              sha256=digest, size_bytes=size, **version_fields)
    objects = request.app.state.originals
    if objects is not None:
        try:
            objects.store(version, settings.storage_root)
        except (ObjectUnavailable, OSError) as exc:
            raise HTTPException(503, "原件存储未完成校验，未创建版本。") from exc
        _permission(database, identity, record.knowledge_base_id, "editor")
    database.add(version)
    database.flush()
    task = ContractTask(id=uuid4(), version_id=version.id)
    database.add(task)
    database.flush()
    database.add(ContractOutbox(task_id=task.id))
    _audit(database, identity, record, "contract.version_uploaded", version.id)
    database.commit()
    return _version_response(version, task)


@router.patch("/contracts/{contract_id}/versions/{version_id}/fields")
def update_fields(contract_id: UUID, version_id: UUID, payload: ContractFields, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor")
    version = _version(database, record, version_id, lock=True)
    changes = payload.model_dump(exclude_unset=True)
    current = {name: getattr(version, name) for name in ContractFields.model_fields}
    _validate_fields({**current, **changes})
    for field, value in changes.items():
        setattr(version, field, value)
    _audit(database, identity, record, "contract.fields_reviewed", version.id)
    database.commit()
    return _version_response(version, database.scalar(select(ContractTask).where(ContractTask.version_id == version.id)))


def _version_extraction(database, version):
    saved = database.get(ContractExtraction, version.id)
    if saved is not None and saved.data.get("schema_version") == EXTRACTION_VERSION:
        return saved, saved.data
    return saved, extract_structured(database.scalars(select_version_chunks(version)).all())


def _structured_response(database, version, extraction):
    latest = select(ContractFieldReview.id, func.row_number().over(
        partition_by=ContractFieldReview.field,
        order_by=(ContractFieldReview.created_at.desc(), ContractFieldReview.id.desc()),
    ).label("position")).where(ContractFieldReview.version_id == version.id,
                                ContractFieldReview.field != "clause").subquery()
    reviews = database.scalars(select(ContractFieldReview).join(latest, latest.c.id == ContractFieldReview.id)
                               .where(latest.c.position == 1))
    record = database.get(Contract, version.contract_id)
    return {**extraction, "current_values": {**_fields(version), "number": record.number, "kind": record.kind},
            "clause_reviews": read_reviews(database, [version.id]).get(version.id, {}), "reviews": {
        row.field: {"id": row.id, "candidate_id": row.candidate["id"], "action": row.action, "value": row.value,
                    "reviewed_at": row.created_at, "extraction_version": row.extraction_version}
        for row in reviews
    }}


@router.get("/contracts/{contract_id}/versions/{version_id}/structured")
def structured_version(contract_id: UUID, version_id: UUID, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id)
    version = _version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    _, extraction = _version_extraction(database, version)
    result = _structured_response(database, version, extraction)
    _permission(database, identity, record.knowledge_base_id)
    return result


@router.post("/contracts/{contract_id}/versions/{version_id}/structured/reviews")
def review_structured_field(contract_id: UUID, version_id: UUID, payload: FieldReview,
                            database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor")
    version = _version(database, record, version_id, lock=True)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    saved, extraction = _version_extraction(database, version)
    candidates = extraction["fields"].get(payload.field, ())
    candidate = next((entry for entry in candidates if entry["id"] == payload.candidate_id), None)
    if candidate is None:
        hint = next((item for item in extraction.get("review_hints", ())
                     if item["id"] == payload.candidate_id), None)
        allowed = {"party": {"party_a", "party_b"}, "currency": {"currency"}}
        if hint is None or payload.field not in allowed[hint["kind"]]:
            raise HTTPException(404, "选定字段的原文候选不存在。")
        if payload.action != "correct" or not payload.value:
            raise HTTPException(422, "线索没有确定的字段值，需要人工指定。")
        if hint["kind"] == "party":
            opposite = "party_b" if payload.field == "party_a" else "party_a"
            if payload.value != hint["value"] or getattr(version, opposite) == hint["value"]:
                raise HTTPException(422, "请核对主体名称和对应角色。")
        candidate = hint
    if (payload.action == "correct") != (payload.value is not None):
        raise HTTPException(422, "修正字段需提交修正值，确认与驳回使用已有候选。")

    target = version
    if payload.field in ("number", "kind"):
        record = _contract(database, identity, contract_id, "editor", lock=True)
        if record.current_version_id != version.id:
            raise HTTPException(409, "历史版本不能更新现行档案编号或类型。")
        target = record
    before = getattr(target, payload.field)
    value = None
    if payload.action != "reject":
        try:
            raw = payload.value if payload.action == "correct" else candidate["value"]
            if target is record:
                value = TypeAdapter(Kind if payload.field == "kind" else Number).validate_python(raw)
            else:
                value = getattr(ContractFields.model_validate({payload.field: raw}), payload.field)
        except ValidationError as exc:
            raise HTTPException(422, "复核后的字段值格式有误。") from exc
        fields = {name: getattr(version, name) for name in ContractFields.model_fields}
        _validate_fields({**fields, payload.field: value})
    _permission(database, identity, record.knowledge_base_id, "editor")
    if saved is None:
        database.add(ContractExtraction(version_id=version.id, data=extraction))
    if payload.action != "reject":
        setattr(target, payload.field, value)
    database.add(ContractFieldReview(
        version_id=version.id, reviewer_id=identity.user_id, field=payload.field, action=payload.action,
        candidate=candidate, extraction_version=extraction["schema_version"],
        previous_value=str(before) if before is not None else None, value=str(value) if value is not None else None,
    ))
    _audit(database, identity, record, "contract.field_candidate_reviewed", version.id)
    try:
        database.flush()
    except IntegrityError as exc:
        database.rollback()
        raise HTTPException(409, "档案字段冲突，请检查编号。") from exc
    result = _structured_response(database, version, extraction)
    database.commit()
    return result


@router.post("/contracts/{contract_id}/versions/{version_id}/structured/clauses")
def review_term(contract_id: UUID, version_id: UUID, payload: ClauseReview, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor")
    version = _version(database, record, version_id, lock=True)
    if version.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    _, extraction = _version_extraction(database, version)
    clause = next((item for item in extraction["clauses"] if item["id"] == payload.candidate_id), None)
    if not clause:
        raise HTTPException(404, "该版本中未找到此条款。")
    prior = read_reviews(database, [version.id]).get(version.id, {}).get(payload.candidate_id)
    if (prior["id"] if prior else None) != payload.previous_review:
        raise HTTPException(409, "复核结论已经变化，请刷新后核对。")
    try:
        reviewed = payload.reviewed(clause)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _permission(database, identity, record.knowledge_base_id, "editor")
    database.add(ContractFieldReview(
        version_id=version.id, reviewer_id=identity.user_id, field="clause", action=payload.action,
        candidate={**clause, "reviewed": reviewed}, extraction_version=extraction["schema_version"],
        previous_value=str(prior["id"]) if prior else None, value=payload.candidate_id,
    ))
    _audit(database, identity, record, "contract.term_reviewed", version.id)
    database.flush()
    result = _structured_response(database, version, extraction)
    database.commit()
    return result


@router.get("/contracts/{contract_id}/versions/{version_id}/file")
def download(contract_id: UUID, version_id: UUID, request: Request, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id)
    version = _version(database, record, version_id)
    if version.state != "ready":
        _permission(database, identity, record.knowledge_base_id, "editor")
    try:
        objects = request.app.state.originals
        root = request.app.state.settings.storage_root
        path = objects.resolve(version, root) if objects else verified_local(version, root)
        _permission(database, identity, record.knowledge_base_id, "viewer" if version.state == "ready" else "editor")
    except ObjectUnavailable as exc:
        raise HTTPException(503, "原件暂不可用或完整性校验失败。") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "原件不可用。") from exc
    return FileResponse(path, media_type=_FILE_TYPES[version.file_format], filename=version.filename,
                        content_disposition_type="inline" if version.file_format == "pdf" else "attachment",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/contracts/{contract_id}/versions/{version_id}/ocr-review")
def get_ocr_review(contract_id: UUID, version_id: UUID, database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor")
    version = _version(database, record, version_id)
    try:
        return {"pages": ocr_review_pages(database, version)}
    except OcrReviewUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/contracts/{contract_id}/versions/{version_id}/ocr-review", status_code=202)
def submit_ocr_review(contract_id: UUID, version_id: UUID, payload: OcrReview,
                      database: Database, identity: Identity):
    record = _contract(database, identity, contract_id, "editor")
    version = _version(database, record, version_id)
    task = database.scalar(select(ContractTask).where(ContractTask.version_id == version.id).with_for_update())
    if task is None:
        raise HTTPException(409, "合同版本没有待复核的 OCR 页面。")
    version = _version(database, record, version_id, lock=True)
    _permission(database, identity, record.knowledge_base_id, "editor")
    page_texts = {page.page: page.text for page in payload.pages}
    if len(page_texts) != len(payload.pages):
        raise HTTPException(422, "同一个页码只能提交一次。")
    try:
        review_ocr_version(database, version, task, reviewer_id=identity.user_id, page_texts=page_texts)
    except OcrReviewUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except InvalidOcrReview as exc:
        raise HTTPException(422, str(exc)) from exc
    _audit(database, identity, record, "contract.ocr_reviewed", version.id)
    database.commit()
    return _version_response(version, task)


def _authorized_task(task_id, database, identity, required="viewer"):
    row = database.execute(select(ContractTask, ContractVersion).join(
        ContractVersion, ContractVersion.id == ContractTask.version_id,
    ).where(ContractTask.id == task_id, ContractVersion.tenant_id == identity.tenant_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "任务不存在或无权访问。")
    task, version = row
    record = _contract(database, identity, version.contract_id, required)
    return task, version, record


@router.get("/contract-tasks/{task_id}")
def task_detail(task_id: UUID, database: Database, identity: Identity):
    task, version, record = _authorized_task(task_id, database, identity)
    if version.state != "ready":
        _permission(database, identity, record.knowledge_base_id, "editor")
    return _task_response(task)


@router.post("/contract-tasks/{task_id}/retry", status_code=202)
def retry(task_id: UUID, database: Database, identity: Identity):
    task, version, record = _authorized_task(task_id, database, identity, "editor")
    if not retry_task(database, task.id):
        raise HTTPException(409, "只有失败任务可以重试。")
    _audit(database, identity, record, "contract.task_retried", version.id)
    database.commit()
    database.refresh(task)
    return _task_response(task)


router.include_router(amendments_router)
