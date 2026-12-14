"""Replay and authenticated local-service quality evaluation.

Local service timing is not HTTP performance; business data is read-only.
Paid-call usage is written independently to the dedicated model usage ledger.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from uuid import UUID

from ..model_usage import summarize_usage, usage_context
from .metrics import score_answer, score_generation, summarize_records
from .ranking import OBSERVED_STAGES, citation_rows, graded_ranking, rank_diagnostics
from .retrieval_metrics import evidence_metrics, summarize_stages
from .semantics import score_semantics
from .trace import capture_trace, record_context


# 接收一个标注题目和一次执行轨迹，逐阶段计算证据覆盖和排序指标，可按需附上回答检查。
def score_trace(case, trace, *, include_answer=False):
    stages = trace.get("stages", {})
    metrics: dict = {stage: evidence_metrics(case["expected_evidence"], rows,
                                     alternative_sets=case.get("accepted_evidence_sets", []))
               for stage, rows in stages.items() if stage in OBSERVED_STAGES}
    if "response" in trace and "context" in stages:
        metrics["citations"] = evidence_metrics(case["expected_evidence"], citation_rows(trace["response"], stages["context"]),
                                               alternative_sets=case.get("accepted_evidence_sets", []))
    for stage in OBSERVED_STAGES:
        if stage in metrics:
            rows = citation_rows(trace["response"], stages["context"]) if stage == "citations" else stages[stage]
            metrics[stage]["graded_ranking"] = graded_ranking(case.get("relevance_judgments"), rows)
    metrics["ranking_requirements"] = case.get("ranking_checks", {"max_first_relevant_rank": 1})
    metrics["rank_diagnostics"] = rank_diagnostics(metrics)
    if "context" in metrics:
        metrics["context"]["incomplete_reason"] = next((row.get("incomplete_reason")
            for row in stages.get("context_status", []) if row.get("incomplete_reason")), None)
    metrics["model_usage"] = summarize_usage(stages.get("model_usage", []), observed="model_usage" in stages)
    metrics["model_usage"]["events"] = stages.get("model_usage", [])
    violations = sum(bool(row.get("scope_violation")) for rows in stages.values() for row in rows)
    if trace.get("error_type"):
        return {"id": case["id"], "status": "error", "error_type": trace["error_type"], "metrics": metrics,
                    "latency_ms": trace.get("latency_ms"), "latency_scope": trace.get("latency_scope")}
    status = "partial"
    if case["answerable"] and metrics.get("context", {}).get("scored"):
        status = "passed" if metrics["context"]["all_evidence_present"] and not metrics["context"].get("incomplete_reason") else "failed"
    if include_answer:
        if "response" not in trace:
            return {"id": case["id"], "status": "skipped", "reason": "no_final_response_in_trace", "metrics": metrics}
        metrics["answer"] = score_answer(case, trace["response"], stages.get("context"))
        metrics["generation"] = score_generation(case, trace)
        metrics["semantics"] = score_semantics(case, trace["response"], stages.get("context"))
        status = "passed" if metrics["answer"]["automatic_proxy_pass"] else "failed"
    if violations:
        status = "failed"
    return {"id": case["id"], "category": case.get("category"), "source_groups": case.get("source_groups", []),
                "difficulty": case.get("difficulty"), "status": status,
                "metrics": metrics, "scope_violation_count": violations,
                "latency_ms": trace.get("latency_ms"), "latency_scope": trace.get("latency_scope"), "response": trace.get("response"),
                "limitation": "Automatic proxy results require semantic review; unlabelled negatives have no retrieval score."}


def replay(cases, trace_path, *, include_answer=False):
    traces = {}
    for line in trace_path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row["id"] in traces:
            raise ValueError("Duplicate case ID in trace file")
        traces[row["id"]] = row
    records = []
    for case in cases:
        if case["id"] not in traces:
            records.append({"id": case["id"], "status": "skipped", "reason": "trace_missing"})
            continue
        fingerprint = traces[case["id"]].get("question_hash")
        if fingerprint and fingerprint != hashlib.sha256(case["question"].encode()).hexdigest():
            records.append({"id": case["id"], "status": "skipped", "reason": "trace_question_changed"})
            continue
        try:
            records.append(score_trace(case, traces[case["id"]], include_answer=include_answer))
        except (KeyError, TypeError, ValueError):
            records.append({"id": case["id"], "status": "error", "reason": "invalid_trace_record"})
    return {"status": "completed", "evaluation_type": "replay_not_a_new_live_run",
                "summary": summarize_records(records), "stages": summarize_stages(records), "records": records}


def token_from_environment(name):
    token = os.getenv(name, "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token or len(token.split(".")) != 3:
        raise ValueError(f"Missing or invalid JWT in environment variable {name}")
    return token


def verified_principal(settings, session, token):
    from sqlalchemy import select

    from ..db.models import User
    from ..security.oidc import OidcTokenVerifier
    from ..security.principal import Principal
    claims = OidcTokenVerifier(issuer=settings.oidc_issuer, audience=settings.oidc_audience,
                               jwks_url=settings.oidc_jwks_url).verify(token)
    user = session.scalars(select(User).where(User.external_subject == claims.subject)).one_or_none()
    if user is None or user.status != "active":
        raise ValueError("Verified identity is not an active mapped application user")
    return Principal(user_id=user.id, tenant_id=user.tenant_id, external_subject=user.external_subject)


def evaluate_local(cases, config, *, include_answer=False, save_traces=None, include_index=False, expected_documents=()):
    from sqlalchemy import select

    from ..config import Settings
    from ..db.models import DocumentChunk, KnowledgeDocument
    from ..db.session import create_database_engine, create_session_factory
    from ..knowledge.answer_service import AnswerService
    from ..knowledge.context.builder import ContextBuilder
    from ..knowledge.retrieval.milvus_store import MilvusVectorStore
    from ..knowledge.retrieval_service import RetrievalService
    from ..security.authorization import AuthorizationService
    settings = Settings()
    vector_store = MilvusVectorStore(settings)
    kb_map = {group: UUID(value) for group, value in config["knowledge_bases"].items()}
    profile = config["profiles"]["全范围测试用户"]
    token = token_from_environment(profile["token_env"])
    engine = create_database_engine(settings.database_url)
    records, index_records = [], []
    trace_stream = None
    try:
        if save_traces:
            # 诊断文件可能包含敏感内容，保存时禁止静默覆盖旧运行产物。
            trace_stream = save_traces.open("x", encoding="utf-8")
        with create_session_factory(engine)() as session:
            principal = verified_principal(settings, session, token)
            authorization = AuthorizationService(session)
            actual_ids = authorization.list_readable_knowledge_base_ids(principal=principal)
            expected_ids = {kb_map[group] for group in profile["expected_groups"]}
            if actual_ids != expected_ids:
                raise ValueError("Full profile effective scope does not match configured fixture")
            if include_index:
                if not {kb_map[row["group"]] for row in expected_documents}.issubset(actual_ids):
                    raise ValueError("Corpus index audit requires access to every expected corpus group")
                expected = {(kb_map[row["group"]], Path(row["file"]).name): row["sha256"]
                            for row in expected_documents}
                seen = set()
                for doc in session.scalars(select(KnowledgeDocument).where(
                        KnowledgeDocument.tenant_id == principal.tenant_id,
                        KnowledgeDocument.knowledge_base_id.in_(actual_ids))):
                    chunks = session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id)).all()
                    valid = (doc.status == "ready" and bool(chunks)
                             and len(chunks) == doc.metadata_json.get("chunk_count")
                             and all(chunk.tenant_id == doc.tenant_id and chunk.knowledge_base_id == doc.knowledge_base_id
                                     and len(chunk.vector_generation) == 32 and chunk.keyword_text.strip()
                                     for chunk in chunks))
                    if valid:
                        expression = ' and '.join(f'{field} == {json.dumps(value)}' for field, value in {
                            "tenant_id": str(doc.tenant_id), "knowledge_base_id": str(doc.knowledge_base_id),
                            "document_id": str(doc.id), "generation": chunks[0].vector_generation,
                        }.items())
                        valid = len({c.vector_generation for c in chunks}) == 1 and vector_store.count(expression) == len(chunks)
                    key = (doc.knowledge_base_id, doc.file_name)
                    seen.add(key)
                    if key in expected:
                        valid = valid and doc.content_hash == expected[key]
                    index_records.append({"id": str(doc.id), "file_name": doc.file_name,
                                              "status": "passed" if valid else "failed", "document_status": doc.status,
                                              "chunk_count": len(chunks)})
                for key in expected.keys() - seen:
                    index_records.append({"id": key[1], "status": "failed", "reason": "expected_corpus_document_missing"})
            if cases:
                retrieval = RetrievalService(settings)
                answer = AnswerService(settings=settings, retrieval_service=retrieval) if include_answer else None
                from ..knowledge.context.parent_selection import (
                    BudgetedParentSelector,
                    parent_selection_scope,
                )
                from ..knowledge.rag_budget import RagBudget, rag_budget_scope
                builder = ContextBuilder(parent_selector=BudgetedParentSelector(settings))
                for case in cases:
                    started = time.perf_counter()
                    trace = None
                    try:
                        kb_id = kb_map.get(case.get("expected_scope"))
                        scope = authorization.require_retrieval_scope(principal=principal, knowledge_base_id=kb_id)
                        required_ids = {kb_map[group] for group in case.get("source_groups", [])}
                        if not required_ids.issubset(scope.knowledge_base_ids):
                            records.append({"id": case["id"], "status": "skipped", "reason": "required_sources_not_authorized"})
                            continue
                        with capture_trace() as trace, usage_context(scope=scope, session=session, settings=settings,
                                                                    actor_user_id=principal.user_id,
                                                                    actor_external_subject=principal.external_subject):
                            if answer is not None:
                                response = answer.answer(case["question"], scope=scope, session=session).model_dump(mode="json")
                            else:
                                documents = retrieval.search(case["question"], scope=scope, session=session)
                                documents = [doc for doc in documents if scope.contains(
                                    doc.metadata.get("tenant_id"), doc.metadata.get("knowledge_base_id"))]
                                with rag_budget_scope(RagBudget.from_settings(settings)), \
                                        parent_selection_scope(scope=scope, session=session):
                                    record_context(builder.build(documents, question=case["question"]))
                                response = None
                        snapshot: dict = dict(trace.to_dict(), id=case["id"], schema_version=1,
                                        origin="jwt_verified_local_backend_services", latency_scope="local_backend_services",
                                        latency_ms=round((time.perf_counter() - started) * 1000, 2),
                                        question_hash=hashlib.sha256(case["question"].encode()).hexdigest())
                        if response is not None:
                            snapshot["response"] = response
                        if trace_stream:
                            trace_stream.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
                            trace_stream.flush()
                        records.append(score_trace(case, snapshot, include_answer=include_answer))
                    except Exception as exc:  # noqa: BLE001 - 单条失败回滚后保留评测记录。
                        session.rollback()
                        if trace_stream and trace is not None:
                            trace_stream.write(json.dumps(dict(trace.to_dict(), id=case["id"], schema_version=1,
                                origin="jwt_verified_local_backend_services", error_type=type(exc).__name__,
                                question_hash=hashlib.sha256(case["question"].encode()).hexdigest()), ensure_ascii=False) + "\n")
                            trace_stream.flush()
                        snapshot = dict(trace.to_dict() if trace is not None else {}, error_type=type(exc).__name__)
                        records.append(score_trace(case, snapshot, include_answer=include_answer))
                    print(f"Evaluated {case['id']}", file=sys.stderr, flush=True)
            # 业务数据只读，模型用量通过独立会话提交。
            session.rollback()
    finally:
        if trace_stream:
            trace_stream.close()
        engine.dispose()
    return {"status": "completed", "evaluation_type": "authenticated_local_backend_not_http_endpoint",
                "runtime": {"tenant_id": str(principal.tenant_id), "user_id": str(principal.user_id),
                             "agentic_rag_mode": getattr(settings, "agentic_rag_mode", "off"),
                             "rag_planner_mode": getattr(settings, "rag_planner_mode", "off"),
                             "rag_repair_enabled": getattr(settings, "rag_repair_enabled", False),
                             "rag_feedback_enabled": getattr(settings, "rag_feedback_enabled", False),
                             "rag_rerank_top_k": getattr(settings, 'rag_rerank_top_k', 8),
                             "rag_parent_context_enabled": getattr(settings, 'rag_parent_context_enabled', False),
                             "embedding_model": settings.embedding_model, "rerank_model": settings.rerank_model,
                             "answer_model": settings.chat_model},
                "summary": summarize_records(records), "stages": summarize_stages(records), "records": records,
                "index": {"status": "completed" if include_index else "skipped",
                           "summary": summarize_records(index_records), "records": index_records},
                "limitations": ["Local execution bypasses HTTP rate limiting/audit; use separate HTTP security and Locust tests.",
                             "Index checks compare corpus hashes with DB metadata, not stored-upload bytes or update/delete convergence."]}
