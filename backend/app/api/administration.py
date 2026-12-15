"""Tenant- and library-scoped operational views. All permissions come from the existing ACLs."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, func, or_, select

from ..analysis.history import read_query_trace, trace_visible
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    Contract,
    ContractAudit,
    ContractChunk,
    ContractQueryTrace,
    ContractStageRun,
    ContractTask,
    ContractVersion,
)
from ..db.models import User
from ..retrieval.context import chunk_source
from ..security.authorization import PERMISSION_LEVELS, AuthorizationService
from . import API_PREFIX
from .grants import router as grants
from .responses import task_response

router = APIRouter(prefix=API_PREFIX)
router.include_router(grants)
Offset = Annotated[int, Query(ge=0, le=2_000_000_000)]
Limit = Annotated[int, Query(ge=1, le=50)]
JobStatus = Literal["queued", "running", "awaiting_review", "succeeded", "failed"]


def _libraries(database, identity, requested):
    permissions = AuthorizationService(database).list_permissions(principal=identity)
    if requested is not None:
        if requested not in permissions:
            raise HTTPException(404, "合同库不存在或无权访问。")
        permissions = {requested: permissions[requested]}
    editable = {key for key, role in permissions.items() if PERMISSION_LEVELS[role] >= PERMISSION_LEVELS["editor"]}
    return set(permissions), editable


def _page(database, statement, offset, limit):
    total = database.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    rows = database.execute(statement.offset(offset).limit(limit)).all()
    return rows, {"total": total, "items": [], "next_offset": offset + len(rows) if offset + len(rows) < total else None}


def _document(record, version):
    return {"library_id": record.knowledge_base_id, "contract_id": record.id,
            "title": record.title, "number": record.number, "version": version.number if version else None}


@router.get("/contract-tasks")
def tasks(database: Database, identity: Identity, library_id: UUID | None = None, contract_id: UUID | None = None,
          status: JobStatus | None = None, offset: Offset = 0, limit: Limit = 20):
    readable, editable = _libraries(database, identity, library_id)
    statement = select(ContractTask, ContractVersion, Contract).select_from(ContractTask).join(
        ContractVersion, ContractVersion.id == ContractTask.version_id,
    ).join(Contract, and_(Contract.id == ContractVersion.contract_id,
                          Contract.tenant_id == ContractVersion.tenant_id,
                          Contract.knowledge_base_id == ContractVersion.knowledge_base_id)).where(
        Contract.tenant_id == identity.tenant_id, Contract.knowledge_base_id.in_(readable),
        or_(Contract.knowledge_base_id.in_(editable), ContractVersion.state == "ready"),
    )
    if status is not None:
        statement = statement.where(ContractTask.status == status)
    if contract_id is not None:
        statement = statement.where(Contract.id == contract_id)
    rows, page = _page(database, statement.order_by(ContractVersion.created_at.desc(), ContractTask.id), offset, limit)
    jobs = {}
    for task, version, record in rows:
        task_data = task_response(task)
        if task_data is None:
            raise RuntimeError("任务查询缺少对应任务。")
        item = {**task_data, **_document(record, version), "created_at": version.created_at,
                "retryable": task.status == "failed" and record.knowledge_base_id in editable, "runs": []}
        jobs[task.id] = item
        page["items"].append(item)
    if jobs:
        runs = select(ContractStageRun).where(ContractStageRun.task_id.in_(jobs)).order_by(
            ContractStageRun.attempt, ContractStageRun.started_at, ContractStageRun.stage.desc())
        for run in database.scalars(runs):
            jobs[run.task_id]["runs"].append({"attempt": run.attempt, "stage": run.stage, "status": run.status,
                                              "started_at": run.started_at, "finished_at": run.finished_at})
    return page


@router.get("/contract-audit")
def audit(database: Database, identity: Identity, library_id: UUID | None = None, contract_id: UUID | None = None,
          offset: Offset = 0, limit: Limit = 20):
    _, editable = _libraries(database, identity, library_id)
    if not editable:
        raise HTTPException(404, "操作记录不存在或无权访问。")
    statement = select(ContractAudit, Contract, ContractVersion, User.name).select_from(ContractAudit).join(
        Contract, and_(Contract.id == ContractAudit.contract_id, Contract.tenant_id == ContractAudit.tenant_id),
    ).outerjoin(ContractVersion, and_(ContractVersion.id == ContractAudit.version_id,
                                      ContractVersion.contract_id == Contract.id,
                                      ContractVersion.knowledge_base_id == Contract.knowledge_base_id,
                                      ContractVersion.tenant_id == Contract.tenant_id)
    ).outerjoin(User, and_(User.tenant_id == ContractAudit.tenant_id, User.id == ContractAudit.actor_id)).where(
        Contract.tenant_id == identity.tenant_id, Contract.knowledge_base_id.in_(editable))
    if contract_id is not None:
        statement = statement.where(Contract.id == contract_id)
    rows, page = _page(database, statement.order_by(ContractAudit.created_at.desc(), ContractAudit.id.desc()), offset, limit)
    page["items"] = [{**_document(record, version), "id": event.id, "action": event.action,
                      "actor": name, "created_at": event.created_at} for event, record, version, name in rows]
    return page


@router.get("/contract-query-traces")
def history(database: Database, identity: Identity, before: UUID | None = None, limit: Limit = 20):
    """Use an owned, still-visible cursor. No counts or IDs of inaccessible queries are returned."""
    allowed = AuthorizationService(database).list_readable_knowledge_base_ids(principal=identity)
    own = select(ContractQueryTrace).where(ContractQueryTrace.tenant_id == identity.tenant_id,
                                           ContractQueryTrace.actor_id == identity.user_id)
    cursor = None
    if before is not None:
        cursor = database.scalar(own.where(ContractQueryTrace.id == before))
        if cursor is None or not trace_visible(cursor, allowed):
            raise HTTPException(404, "查询记录不可用，请刷新。")
    items = []
    while allowed:
        statement = own
        if cursor:
            statement = statement.where(or_(ContractQueryTrace.created_at < cursor.created_at, and_(
                ContractQueryTrace.created_at == cursor.created_at, ContractQueryTrace.id < cursor.id)))
        batch = database.scalars(statement.order_by(ContractQueryTrace.created_at.desc(),
                                                     ContractQueryTrace.id.desc()).limit(64)).all()
        for row in batch:
            if trace_visible(row, allowed):
                if len(items) == limit:
                    return {"items": items, "next_before": items[-1]["id"]}
                items.append({"id": row.id, "mode": row.mode, "created_at": row.created_at,
                              "result_count": row.result_count, "elapsed_ms": row.elapsed_ms,
                              "topics": row.details["topics"], "offset": row.details["offset"]})
        if len(batch) < 64:
            break
        cursor = batch[-1]
    return {"items": items, "next_before": None}


@router.get("/contract-query-traces/{trace_id}/review")
def review_history(trace_id: UUID, database: Database, identity: Identity):
    """Re-read references from authorized SQL rows. Original questions and snippets are never copied to history."""
    trace = read_query_trace(trace_id, database, identity)
    sources = {}
    for record in trace["contracts"]:
        for result in record["results"]:
            for ref in result["citations"]:
                key = (UUID(record["version_id"]), ref["chunk_id"])
                sources.setdefault(key, []).append(result["topic"])
    for extra in trace.get("sources", []):
        key = (UUID(extra["version_id"]), extra["chunk_id"])
        sources.setdefault(key, []).append(extra["citation"])
    readable = AuthorizationService(database).list_readable_knowledge_base_ids(principal=identity)
    versions = {UUID(row["version_id"]) for row in trace["contracts"] if row["version_id"]}
    versions.update(key[0] for key in sources)
    contracts = {UUID(row["contract_id"]) for row in trace["contracts"]}
    lookup = select(Contract, ContractVersion).outerjoin(ContractVersion, and_(
        ContractVersion.contract_id == Contract.id, ContractVersion.tenant_id == Contract.tenant_id,
        ContractVersion.knowledge_base_id == Contract.knowledge_base_id, ContractVersion.id.in_(versions),
        ContractVersion.state == "ready",
    )).where(Contract.tenant_id == identity.tenant_id, Contract.knowledge_base_id.in_(readable),
             or_(Contract.id.in_(contracts), ContractVersion.id.in_(versions)))
    documents, titles = {}, {}
    for record, version in database.execute(lookup):
        titles[record.id] = {"id": record.id, "number": record.number, "title": record.title}
        if version is not None:
            documents[version.id] = {**_document(record, version), "version_id": version.id}
    if not contracts.issubset(titles) or set(documents) != versions:
        raise HTTPException(404, "合同或版本已不可用。")
    evidence = {}
    if sources:
        rows = select(ContractChunk).where(ContractChunk.tenant_id == identity.tenant_id,
                                           ContractChunk.knowledge_base_id.in_(readable),
                                           ContractChunk.version_id.in_(versions),
                                           ContractChunk.id.in_([key[1] for key in sources]))
        for chunk in database.scalars(rows):
            key = (chunk.version_id, chunk.id)
            document = documents[chunk.version_id]
            if key in sources and document["library_id"] == chunk.knowledge_base_id:
                evidence[key] = {**document, **chunk_source(chunk), "labels": list(dict.fromkeys(sources[key]))}
    if set(evidence) != set(sources):
        raise HTTPException(404, "原文引用已经不可用。")
    read_query_trace(trace_id, database, identity)
    return {"documents": [titles[UUID(row["contract_id"])] for row in trace["contracts"]],
            "evidence": [evidence[key] for key in sources], "steps": trace.get("steps", [])}
