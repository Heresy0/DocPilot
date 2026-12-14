"""仅在调用方显式开启时记录合同检索和模型用量。检索正文须通过授权范围检查。"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from math import isfinite
from pathlib import PurePosixPath


@dataclass
class EvaluationTrace:
    stages: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    query: str = ""

    def to_dict(self):
        return deepcopy({"query": self.query, "scope": self.scope, "stages": self.stages})
_current: ContextVar["EvaluationTrace | None"] = ContextVar("evaluation_trace", default=None)


@contextmanager
def capture_trace():
    trace = EvaluationTrace()
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def record_model_usage(row):
    trace = _current.get()
    if trace is not None:
        trace.stages.setdefault("model_usage", []).append(deepcopy(row))


def start_model_usage():
    trace = _current.get()
    if trace is not None:
        trace.stages.setdefault("model_usage", [])


def record_scope(query, scope):
    trace = _current.get()
    if trace is not None:
        trace.query = query
        trace.scope = {"tenant_id": str(scope.tenant_id),
                           "knowledge_base_ids": sorted(map(str, scope.knowledge_base_ids))}


def _in_scope(trace, metadata):
    return (str(metadata.get("tenant_id")) == trace.scope.get("tenant_id")
            and str(metadata.get("knowledge_base_id")) in trace.scope.get("knowledge_base_ids", []))


def record_documents(stage, documents):
    trace = _current.get()
    if trace is None:
        return
    rows = []
    for rank, document in enumerate(documents, 1):
        metadata = document.metadata
        # 即使检索器返回错误范围的数据，诊断文件也要遵守原有授权边界。
        if not _in_scope(trace, metadata):
            rows.append({"rank": rank, "scope_violation": True, "content": "", "document_name": ""})
            continue
        name = metadata.get("document_name") or PurePosixPath(str(metadata.get("source", "")).replace("\\", "/")).name
        rows.append({"rank": rank, "document_name": str(name), "content": document.page_content,
                         "chunk_id": str(getattr(document, "id", None) or metadata.get("chunk_id") or ""),
                         "document_id": str(metadata.get("document_id") or ""),
                         "tenant_id": str(metadata.get("tenant_id")),
                         "knowledge_base_id": str(metadata.get("knowledge_base_id")),
                         "rerank_status": metadata.get("rerank_status"),
                         "policy": metadata.get("policy"),
                         "policy_selection": metadata.get("policy_selection"),
                         "matched_incident_ids": metadata.get('matched_incident_ids', []),
                         "evidence_role": metadata.get("evidence_role"),
                         "quality": metadata.get("quality"),
                         "vector_generation": metadata.get("vector_generation"),
                         "cleaning_version": metadata.get("cleaning_version"),
                         "chunk_type": metadata.get("chunk_type"),
                         "parser": metadata.get("parser"),
                         "section_path": metadata.get("section_path")})
        if metadata.get('parent_id'):
            rows[-1]['parent_id'] = metadata['parent_id']
        for key in ("rrf_rank", "rrf_score", "rerank_score", "model_rank", "final_rank"):
            value = metadata.get(key)
            if type(value) in (int, float) and isfinite(value):
                rows[-1][key] = value
    trace.stages[stage] = rows
