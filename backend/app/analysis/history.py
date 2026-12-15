"""Store citations and recheck access when a query is reopened."""

from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.contracts import ContractQueryTrace
from ..security.authorization import AuthorizationService
from ..security.principal import Principal


def save_query_trace(
    database,
    identity,
    question,
    topics,
    mode,
    candidates,
    findings,
    count,
    offset,
    elapsed_ms,
    extra=None,
    *,
    scope,
):
    entries = []
    for index, (contract, version) in enumerate(candidates):
        entries.append(
            {
                "library_id": str(contract.knowledge_base_id),
                "contract_id": str(contract.id),
                "version_id": str(version.id) if version else None,
                "results": [
                    {
                        "topic": items[index]["topic"],
                        "status": items[index]["status"],
                        "citations": [
                            {
                                key: reference[key]
                                for key in ("chunk_id", "page", "source_kind", "source_anchor")
                                if key in reference
                            }
                            for reference in items[index]["evidence"]
                        ],
                        **(
                            {"context_chunk_ids": [item["chunk_id"] for item in items[index]["context"]]}
                            if items[index].get("context")
                            else {}
                        ),
                    }
                    for items in findings
                ],
            }
        )
    details = {"offset": offset, "topics": list(topics), "contracts": entries, **(extra or {})}
    # A count/total can include other libraries beyond the retrieved page.
    if count > len(entries) or not entries:
        required = set(details.get("also_requires", ()))
        details["also_requires"] = sorted(required | {str(key) for key in scope})
        details["complete_scope"] = True
    trace = ContractQueryTrace(
        id=uuid4(),
        tenant_id=identity.tenant_id,
        actor_id=identity.user_id,
        question_sha256=sha256(question.encode("utf-8")).hexdigest(),
        mode=mode,
        result_count=count,
        elapsed_ms=elapsed_ms,
        details=details,
    )
    database.add(trace)
    database.commit()
    return trace.id


def trace_visible(trace, allowed):
    details = trace.details
    # Old truncated traces lack a complete permission snapshot. Fail closed.
    if trace.result_count > len(details["contracts"]) and not details.get("complete_scope"):
        return False
    required = {UUID(item["library_id"]) for item in details["contracts"]}
    required.update(UUID(key) for key in details.get("also_requires", []))
    return bool(allowed) and required <= allowed


def read_query_trace(trace_id: UUID, database: Session, identity: Principal):
    trace = database.scalar(
        select(ContractQueryTrace).where(
            ContractQueryTrace.id == trace_id,
            ContractQueryTrace.tenant_id == identity.tenant_id,
            ContractQueryTrace.actor_id == identity.user_id,
        )
    )
    if trace is None or not trace_visible(
        trace, AuthorizationService(database).list_readable_knowledge_base_ids(principal=identity)
    ):
        raise HTTPException(404, "查询记录不存在或无权访问。")
    return {
        "id": trace.id,
        "mode": trace.mode,
        "result_count": trace.result_count,
        "elapsed_ms": trace.elapsed_ms,
        "created_at": trace.created_at,
        **trace.details,
    }
