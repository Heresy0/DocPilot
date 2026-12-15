"""One permission-scoped comparison for both direct and graph queries."""

from time import monotonic

from fastapi import HTTPException
from sqlalchemy import func, select

from ..contracts.amendments import amendments_for_comparison
from ..contracts.records import matching_contracts, normalize_party, version_extraction, version_fields
from ..contracts.structured import EXTRACTION_VERSION
from ..contracts.terms import filter_terms, read_reviews
from ..db.contracts import (
    Contract,
    ContractVersion,
)
from ..retrieval.cache import cache_identity, version_key
from ..retrieval.search import find_evidence
from ..security.authorization import AuthorizationService
from .evidence import clause_excerpt
from .history import save_query_trace

COMPARE_LIMIT = 20
_RERANK_WINDOW_SECONDS = 6.0


def comparison_filters(payload, plan):
    if payload.party and plan.party and normalize_party(payload.party) != normalize_party(plan.party):
        raise HTTPException(422, "问题中的合同对方与筛选条件不同。")
    if payload.currency and plan.currency and payload.currency != plan.currency:
        raise HTTPException(422, "问题中的币种与筛选条件不同。")

    minimum = max(
        (value for value in (payload.minimum_amount, plan.minimum_amount) if value is not None), default=None
    )
    minimum_inclusive = minimum != plan.minimum_amount or plan.minimum_inclusive
    maximum = plan.maximum_amount
    if (
        minimum is not None
        and maximum is not None
        and (minimum > maximum or (minimum == maximum and not (minimum_inclusive and plan.maximum_inclusive)))
    ):
        raise HTTPException(422, "问题与筛选条件的金额范围没有交集。")
    effective = payload.model_copy(
        update={
            "party": payload.party or plan.party,
            "currency": payload.currency or plan.currency,
            "minimum_amount": minimum,
            "expires_from": max(
                (value for value in (payload.expires_from, plan.expires_from) if value), default=None
            ),
            "expires_to": min(
                (value for value in (payload.expires_to, plan.expires_to) if value), default=None
            ),
        }
    )
    filters = effective.model_dump(
        mode="json",
        exclude_none=True,
        include={
            "library_id",
            "party",
            "currency",
            "minimum_amount",
            "expires_from",
            "expires_to",
            "kind",
        },
    )
    if minimum is not None:
        filters["minimum_inclusive"] = minimum_inclusive
    if maximum is not None:
        filters.update(maximum_amount=str(maximum), maximum_inclusive=plan.maximum_inclusive)
    return effective, minimum_inclusive, filters


def _comparison_quotes(
    database,
    request,
    identity,
    candidates,
    topic,
    question,
    *,
    indexed,
    query_vector,
    rerank_until,
    extractions,
    prefix,
):
    cache = request.app.state.contract_cache
    vectors = request.app.state.contract_vectors
    reranker = request.app.state.contract_reranker
    selected = []
    for contract, version in candidates:
        ready = version is not None and version.state == "ready"
        evidence = []
        vector_hits = []
        if version is not None and ready:
            generation = (
                vectors.generation(version) if query_vector is not None and version.id in indexed else None
            )
            source_quotes = None
            if topic in {"payment", "breach"} and version.id in extractions:
                source_quotes = {}
                for clause in extractions[version.id]["clauses"]:
                    if clause["topic"] == topic:
                        source = clause["source"]
                        source_quotes.setdefault(source["chunk_id"], []).append(source["text"])
            ranker = reranker if monotonic() < rerank_until else None
            key = (
                "clause-candidates-v2",
                version_key(prefix, version),
                EXTRACTION_VERSION,
                question,
                topic,
                generation,
                bool(source_quotes is not None),
                bool(ranker),
                getattr(ranker, "model", None),
            )
            cached = cache.get("query", key)
            if cached is not None:
                evidence = cached["evidence"]
                vector_hits.append(cached["hits"])
            else:
                evidence = find_evidence(
                    database,
                    version,
                    question,
                    topic=topic,
                    query_vector=query_vector if generation is not None else None,
                    vector_store=vectors.vector_store if generation is not None else None,
                    vector_generation=generation,
                    vector_observer=vector_hits.append,
                    reranker=ranker,
                    source_quotes=source_quotes,
                )
                if evidence and (generation is None or sum(vector_hits)):
                    cache.put("query", key, {"evidence": evidence, "hits": sum(vector_hits)})
        excerpt = clause_excerpt(evidence, topic=topic)
        if (
            excerpt is None
            and evidence
            and topic in {"payment", "breach"}
            and version is not None
            and version.id in extractions
        ):
            excerpt = {"chunk_id": evidence[0]["chunk_id"], "text": evidence[0]["text"].partition("\n…\n")[0]}
        selected.append(
            {
                "contract_id": contract.id,
                "topic": topic,
                "status": "evidence" if evidence else "insufficient_evidence" if ready else "not_ready",
                "retrieval_mode": "hybrid" if sum(vector_hits) else "lexical" if ready else "none",
                "evidence": evidence,
                "summary": excerpt,
            }
        )
    amendments = amendments_for_comparison(database, identity, candidates, topic)
    for item in selected:
        request.app.state.telemetry.search.labels(topic, item["retrieval_mode"], item["status"]).inc()
        item["amendments"] = amendments.get(item["contract_id"], [])
    return selected


def comparison_scope(payload, database, identity, plan):
    effective, minimum_inclusive, filters = comparison_filters(payload, plan)
    authorization = AuthorizationService(database)
    scope = authorization.list_readable_knowledge_base_ids(principal=identity)
    matching = matching_contracts(
        database,
        identity,
        effective,
        ids=payload.contract_ids,
        version_id=payload.version_id,
        scope=scope,
        minimum_inclusive=minimum_inclusive,
        maximum_amount=plan.maximum_amount,
        maximum_inclusive=plan.maximum_inclusive,
    )
    if plan.terms.active():
        if payload.version_id and database.execute(matching).first() is None:
            raise HTTPException(404, "版本不存在或无权访问。")
        filters["reviewed_terms"] = plan.terms.describe()
        authorized = (
            matching.with_only_columns(ContractVersion.id, maintain_column_froms=True)
            .where(
                ContractVersion.state == "ready",
            )
            .correlate(None)
        )
        matching = filter_terms(matching, plan.terms, authorized)
    return effective, filters, matching, scope


def execute_comparison(payload, request, database, identity, plan, started, *, tools=None):
    effective, filters, matching, scope = comparison_scope(payload, database, identity, plan)
    authorization = AuthorizationService(database)
    count = database.scalar(select(func.count()).select_from(matching.order_by(None).subquery()))
    candidates = database.execute(
        matching.order_by(Contract.created_at.desc(), Contract.id).offset(payload.offset).limit(COMPARE_LIMIT)
    ).all()
    if payload.version_id and not candidates and not plan.terms.active():
        raise HTTPException(404, "版本不存在或无权访问。")

    vectors = request.app.state.contract_vectors
    indexed = {
        version.id
        for _, version in candidates
        if plan.topics and vectors is not None and version is not None and vectors.is_ready(version)
    }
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
            value = version_extraction(database, version)[1]
            cache.put("metadata", key, value)
        return value

    extractions = (
        {
            version.id: extraction_for(version)
            for _, version in candidates
            if version is not None and version.state == "ready"
        }
        if len(plan.topics) > 1
        else {}
    )
    findings = [
        _comparison_quotes(
            database,
            request,
            identity,
            candidates,
            topic,
            payload.question,
            indexed=indexed,
            query_vector=query_vector,
            rerank_until=rerank_until,
            extractions=extractions,
            prefix=prefix,
        )
        for topic in plan.topics
    ]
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
    result_scope = (
        {"party": effective.party, "topic": plan.topics[0]}
        if len(plan.topics) == 1
        else {
            "party": effective.party,
            "mode": mode,
            "topics": list(plan.topics),
            "filters": filters,
        }
    )
    rows = []
    reviewed = read_reviews(database, [v.id for _, v in candidates if v]) if plan.topics else {}
    for index, (contract, version) in enumerate(candidates):
        row = {
            "contract_id": contract.id,
            "title": contract.title,
            "version_id": version.id if version else None,
            "version": version.number if version else None,
        }
        if version and version.id in reviewed:
            row["reviewed_terms"] = [
                decision
                for decision in reviewed[version.id].values()
                if decision["action"] != "reject" and decision["clause"]["topic"] in plan.topics
            ]
        if len(findings) == 1:
            row.update({key: value for key, value in findings[0][index].items() if key != "topic"})
        elif findings:
            row["topics"] = [
                {key: value for key, value in items[index].items() if key != "contract_id"}
                for items in findings
            ]
            if version and version.id in extractions:
                extraction = extractions[version.id]
                for item in row["topics"]:
                    cited = {source["chunk_id"] for source in item["evidence"]}
                    item["clauses"] = [
                        clause
                        for clause in extraction["clauses"]
                        if clause["topic"] == item["topic"] and clause["source"]["chunk_id"] in cited
                    ]
        else:
            row.update(number=contract.number, **version_fields(version))
        rows.append(row)
    next_offset = payload.offset + len(rows)
    more = bool(rows and next_offset < count)
    if tools is not None:
        tools.update(candidates=candidates, findings=findings, scope=scope, matching=matching)
        trace_id = None
    else:
        trace_id = save_query_trace(
            database,
            identity,
            payload.question,
            plan.topics,
            mode,
            candidates,
            findings,
            count,
            payload.offset,
            round((monotonic() - started) * 1000),
            scope=scope,
        )
    return {
        "count": count,
        "truncated": more,
        "next_offset": next_offset if more else None,
        "rows": rows,
        "scope": result_scope,
        "filters": filters,
        "trace_id": trace_id,
        "analysis_mode": "model_assisted" if assisted else "extractive" if findings else "structured",
    }
