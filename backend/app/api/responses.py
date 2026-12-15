"""Response shapes shared by contract, version and task routes."""

from ..contracts.records import version_fields


def contract_response(record, version=None):
    return {
        "id": record.id,
        "library_id": record.knowledge_base_id,
        "number": record.number,
        "title": record.title,
        "kind": record.kind,
        "current_version_id": record.current_version_id,
        "current_version_no": record.current_version_no,
        "latest_version_no": record.latest_version_no,
        **version_fields(version),
    }


def task_response(task):
    if task is None:
        return None
    return {
        "id": task.id,
        "version_id": task.version_id,
        "status": task.status,
        "stage": task.stage,
        "attempts": task.attempts,
        "last_error": task.last_error,
    }


def version_response(version, task):
    return {
        "id": version.id,
        "number": version.number,
        "filename": version.filename,
        "state": version.state,
        "created_at": version.created_at,
        "file_format": version.file_format,
        "ocr_reviewed_at": version.reviewed_at,
        "field_evidence": version.field_evidence,
        "task": task_response(task),
        **version_fields(version),
    }
