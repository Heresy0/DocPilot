"""Version upload, download, context, differences and OCR review."""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import select

from ..contracts.access import (
    record_audit,
    require_contract,
    require_permission,
    require_version,
)
from ..contracts.records import validate_fields
from ..contracts.schemas import (
    ContractFields,
    OcrReview,
)
from ..contracts.upload_mode import require_legacy_writer
from ..contracts.version_diff import VersionDiffError, compare_versions
from ..core.dependencies import Database, Identity
from ..db.contracts import (
    ContractOutbox,
    ContractTask,
    ContractVersion,
)
from ..retrieval.context import chunk_source, parent_chunks
from ..storage.local import InvalidContractFile, store_original
from ..storage.objects import ObjectUnavailable, verified_local
from ..workers.worker import (
    InvalidOcrReview,
    OcrReviewUnavailable,
    ocr_review_pages,
    review_ocr_version,
)
from . import API_PREFIX
from .responses import version_response

router = APIRouter(prefix=API_PREFIX)
_FILE_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


@router.get("/contracts/{contract_id}/versions/{version_id}/context/{chunk_id}")
def get_context(
    contract_id: UUID,
    version_id: UUID,
    chunk_id: str,
    database: Database,
    identity: Identity,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    record = require_contract(database, identity, contract_id)
    version = require_version(database, record, version_id)
    if version.state != "ready":
        raise HTTPException(404, "该版本尚未发布。")
    kind, parts = parent_chunks(database, version, chunk_id)
    require_permission(database, identity, record.knowledge_base_id)
    end = offset + 40
    return {
        "contract_id": record.id,
        "version_id": version.id,
        "kind": kind,
        "count": len(parts),
        "items": [{**chunk_source(part), "matched": part.id == chunk_id} for part in parts[offset:end]],
        "next_offset": end if end < len(parts) else None,
    }


@router.get("/contracts/{contract_id}/version-diff")
def version_diff(
    contract_id: UUID, old_version_id: UUID, new_version_id: UUID, database: Database, identity: Identity
):
    record = require_contract(database, identity, contract_id)
    old = require_version(database, record, old_version_id)
    new = require_version(database, record, new_version_id)
    if old.state != "ready" or new.state != "ready":
        raise HTTPException(404, "可检索版本不存在。")
    try:
        result = compare_versions(database, old, new)
    except VersionDiffError as exc:
        raise HTTPException(422, str(exc)) from exc
    require_permission(database, identity, record.knowledge_base_id)
    return result


@router.post("/contracts/{contract_id}/versions", status_code=202)
def upload(
    contract_id: UUID,
    request: Request,
    database: Database,
    identity: Identity,
    file: Annotated[UploadFile, File()],
    fields: Annotated[str, Form()] = "{}",
):
    require_contract(database, identity, contract_id, "editor")
    require_legacy_writer(database)
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    stem, separator, file_format = filename.lower().rpartition(".")
    if (
        not stem
        or not separator
        or file_format not in _FILE_TYPES
        or len(filename) > 240
        or any(ord(char) < 32 for char in filename)
    ):
        raise HTTPException(422, "请选择有效的 PDF 或 DOCX 文件。")
    try:
        version_fields = ContractFields.model_validate_json(fields).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "版本字段格式有误。") from exc
    validate_fields(version_fields)
    settings = request.app.state.settings
    try:
        key, digest, size = store_original(
            settings.storage_root, file.file, settings.max_upload_bytes, file_format=file_format
        )
    except InvalidContractFile as exc:
        raise HTTPException(422, str(exc)) from exc

    record = require_contract(database, identity, contract_id, "editor", lock=True)
    prior = database.scalar(
        select(ContractVersion).where(
            ContractVersion.contract_id == record.id,
            ContractVersion.tenant_id == record.tenant_id,
            ContractVersion.sha256 == digest,
        )
    )
    if prior is not None:
        (settings.storage_root / key).unlink(missing_ok=True)
        return version_response(
            prior, database.scalar(select(ContractTask).where(ContractTask.version_id == prior.id))
        )

    record.latest_version_no += 1
    version = ContractVersion(
        id=uuid4(),
        contract_id=record.id,
        tenant_id=record.tenant_id,
        knowledge_base_id=record.knowledge_base_id,
        number=record.latest_version_no,
        filename=filename,
        file_format=file_format,
        object_key=key,
        sha256=digest,
        size_bytes=size,
        **version_fields,
    )
    objects = request.app.state.originals
    if objects is not None:
        try:
            objects.store(version, settings.storage_root)
        except (ObjectUnavailable, OSError) as exc:
            raise HTTPException(503, "原件存储未完成校验，未创建版本。") from exc
        require_permission(database, identity, record.knowledge_base_id, "editor")
    database.add(version)
    database.flush()
    task = ContractTask(id=uuid4(), version_id=version.id)
    database.add(task)
    database.flush()
    database.add(ContractOutbox(task_id=task.id))
    record_audit(database, identity, record, "contract.version_uploaded", version.id)
    database.commit()
    return version_response(version, task)


@router.patch("/contracts/{contract_id}/versions/{version_id}/fields")
def update_fields(
    contract_id: UUID, version_id: UUID, payload: ContractFields, database: Database, identity: Identity
):
    record = require_contract(database, identity, contract_id, "editor")
    version = require_version(database, record, version_id, lock=True)
    changes = payload.model_dump(exclude_unset=True)
    current = {name: getattr(version, name) for name in ContractFields.model_fields}
    validate_fields({**current, **changes})
    for field, value in changes.items():
        setattr(version, field, value)
    record_audit(database, identity, record, "contract.fields_reviewed", version.id)
    database.commit()
    return version_response(
        version, database.scalar(select(ContractTask).where(ContractTask.version_id == version.id))
    )


@router.get("/contracts/{contract_id}/versions/{version_id}/file")
def download(contract_id: UUID, version_id: UUID, request: Request, database: Database, identity: Identity):
    record = require_contract(database, identity, contract_id)
    version = require_version(database, record, version_id)
    if version.state != "ready":
        require_permission(database, identity, record.knowledge_base_id, "editor")
    try:
        objects = request.app.state.originals
        root = request.app.state.settings.storage_root
        path = objects.resolve(version, root) if objects else verified_local(version, root)
        require_permission(
            database, identity, record.knowledge_base_id, "viewer" if version.state == "ready" else "editor"
        )
    except ObjectUnavailable as exc:
        raise HTTPException(503, "原件暂不可用或完整性校验失败。") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "原件不可用。") from exc
    return FileResponse(
        path,
        media_type=_FILE_TYPES[version.file_format],
        filename=version.filename,
        content_disposition_type="inline" if version.file_format == "pdf" else "attachment",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/contracts/{contract_id}/versions/{version_id}/ocr-review")
def get_ocr_review(contract_id: UUID, version_id: UUID, database: Database, identity: Identity):
    record = require_contract(database, identity, contract_id, "editor")
    version = require_version(database, record, version_id)
    try:
        return {"pages": ocr_review_pages(database, version)}
    except OcrReviewUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/contracts/{contract_id}/versions/{version_id}/ocr-review", status_code=202)
def submit_ocr_review(
    contract_id: UUID, version_id: UUID, payload: OcrReview, database: Database, identity: Identity
):
    record = require_contract(database, identity, contract_id, "editor")
    version = require_version(database, record, version_id)
    task = database.scalar(select(ContractTask).where(ContractTask.version_id == version.id).with_for_update())
    if task is None:
        raise HTTPException(409, "合同版本没有待复核的 OCR 页面。")
    version = require_version(database, record, version_id, lock=True)
    require_permission(database, identity, record.knowledge_base_id, "editor")
    page_texts = {page.page: page.text for page in payload.pages}
    if len(page_texts) != len(payload.pages):
        raise HTTPException(422, "同一个页码只能提交一次。")
    try:
        review_ocr_version(database, version, task, reviewer_id=identity.user_id, page_texts=page_texts)
    except OcrReviewUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except InvalidOcrReview as exc:
        raise HTTPException(422, str(exc)) from exc
    record_audit(database, identity, record, "contract.ocr_reviewed", version.id)
    database.commit()
    return version_response(version, task)
