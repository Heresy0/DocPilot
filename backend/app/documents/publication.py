# 索引状态说明分块是否就绪，发布状态决定该版本能否参与检索和引用预览。
"""Explicit source publication, independent of asynchronous indexing status."""
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_

from ..db.models import KnowledgeDocument


def publication(document):
    value = (document.metadata_json or {}).get("publication")
    # 早于审核流程的文档没有 publication 字段，沿用历史发布状态。
    if value is None:
        return {"state": "legacy_published", "revision": 0}
    return value if isinstance(value, dict) else {"state": "draft", "revision": 0}


def is_published(document):
    return publication(document).get("state") in ("published", "legacy_published")


def requires_manufacturing_review(document: KnowledgeDocument) -> bool:
    metadata = document.metadata_json or {}
    return metadata.get("manufacturing_review_required") is True or "manufacturing" in metadata


# 为 SQL 查询提供统一的发布条件，与 is_published 对单条记录的可见性约定对应。
def published_predicate():
    metadata = KnowledgeDocument.metadata_json
    return or_(metadata["publication"].as_string().is_(None),
               metadata["publication"]["state"].as_string() == "published")


def pending_publication(previous=None):
    return {"state": "draft", "revision": (previous or {}).get("revision", 0) + 1}


def require_review(document):
    # 新索引切换时递增审核修订号并恢复草稿状态，旧版的审核结果只对应旧内容。
    document.metadata_json = {**dict(document.metadata_json or {}),
                             "publication": pending_publication(publication(document))}


def _versioned_publication(document, *, state):
    return {"state": state, "revision": publication(document).get("revision", 0) + 1,
            "document_version": document.version, "content_hash": document.content_hash,
            "chunking_version": (document.metadata_json or {}).get("chunking_version")}


def reviewed_publication(document, *, state, actor_id, note, acknowledge_ocr):
    return {**_versioned_publication(document, state=state),
            "reviewed_by": str(actor_id), "reviewed_at": datetime.now(UTC).isoformat(),
            "review_note": note, "ocr_limitation_acknowledged": acknowledge_ocr}


def apply_index_publication(document: KnowledgeDocument, *, automatic: bool) -> bool:
    metadata: dict[str, Any] = dict(document.metadata_json)
    previous = publication(document)
    state = previous.get("state")
    if state == "withdrawn" or (state == "draft" and previous.get("reviewed_by")):
        # 重建索引不能解除人工撤回或退回，同时使旧复核页面的修订号失效。
        metadata["publication"] = {**previous, "revision": previous.get("revision", 0) + 1}
        document.metadata_json = metadata
        return False
    if (not automatic or document.status != "ready" or not metadata.get("chunk_count")
            or metadata.get("quality", {}).get("review_required") or requires_manufacturing_review(document)):
        require_review(document)
        return False

    metadata["publication"] = {
        **_versioned_publication(document, state="published"),
        "method": "automatic",
        "published_at": datetime.now(UTC).isoformat(),
        "reviewed_by": None,
        "reviewed_at": None,
        "review_note": "",
        "ocr_limitation_acknowledged": False,
    }
    document.metadata_json = metadata
    return True
