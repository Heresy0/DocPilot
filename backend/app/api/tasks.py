"""Read or retry a task within an authorized contract."""

from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
)
from sqlalchemy import select

from ..contracts.access import record_audit, require_contract, require_permission
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    ContractTask,
    ContractVersion,
)
from ..workers.worker import retry_task
from . import API_PREFIX
from .responses import task_response

router = APIRouter(prefix=API_PREFIX)


def _authorized_task(task_id, database, identity, required="viewer"):
    row = database.execute(
        select(ContractTask, ContractVersion)
        .join(
            ContractVersion,
            ContractVersion.id == ContractTask.version_id,
        )
        .where(ContractTask.id == task_id, ContractVersion.tenant_id == identity.tenant_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "任务不存在或无权访问。")
    task, version = row
    record = require_contract(database, identity, version.contract_id, required)
    return task, version, record


@router.get("/contract-tasks/{task_id}")
def task_detail(task_id: UUID, database: Database, identity: Identity):
    task, version, record = _authorized_task(task_id, database, identity)
    if version.state != "ready":
        require_permission(database, identity, record.knowledge_base_id, "editor")
    return task_response(task)


@router.post("/contract-tasks/{task_id}/retry", status_code=202)
def retry(task_id: UUID, database: Database, identity: Identity):
    task, version, record = _authorized_task(task_id, database, identity, "editor")
    if not retry_task(database, task.id):
        raise HTTPException(409, "只有失败任务可以重试。")
    record_audit(database, identity, record, "contract.task_retried", version.id)
    database.commit()
    database.refresh(task)
    return task_response(task)
