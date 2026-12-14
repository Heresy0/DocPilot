# 文档索引与查询共用的嵌入客户端和文件标识工具，问答编排入口在 answer_service。

import hashlib
from pathlib import Path
from typing import Protocol

from langchain_core.embeddings import Embeddings

from ..db.models import EMBEDDING_DIMENSION
from .model_clients import OpenAIEmbeddings
from .retrieval.audited_embeddings import AuditedEmbeddings

# 索引服务用此版本判断是否可复用现有分块，切分规则变化时需同步更新。
CHUNKING_VERSION = "structured-v7"


class EmbeddingSettings(Protocol):
    chat_api_key: str
    chat_base_url: str
    embedding_model: str


def create_embeddings(
    settings: EmbeddingSettings,
) -> Embeddings:
    """创建用于入库和查询的嵌入模型。"""
    # 入库时先在应用内分块，关闭 SDK 的二次拆分，并由审计包装器记录调用。
    return AuditedEmbeddings(OpenAIEmbeddings(
        model=settings.embedding_model,
        openai_api_key=settings.chat_api_key,
        base_url=settings.chat_base_url,
        dimensions=EMBEDDING_DIMENSION,
        check_embedding_ctx_length=False,
        chunk_size=10,
        request_timeout=getattr(settings, "embedding_timeout_seconds", 30),
        max_retries=0,
    ))


def calculate_file_hash(
    file_path: str | Path,
) -> str:
    """计算文件内容的SHA-256。"""
    path = Path(file_path).resolve()
    hasher = hashlib.sha256()

    with path.open("rb") as file:
        while data := file.read(1024 * 1024):
            hasher.update(data)

    return hasher.hexdigest()


def calculate_source_id(
    file_path: str | Path,
) -> str:
    """根据正式文件路径生成稳定的文档来源标识。"""
    # 来源标识用于匹配同一位置的后续上传，内容是否变化由文件哈希判断。
    path = Path(file_path).resolve()
    return hashlib.sha256(
        str(path).lower().encode("utf-8")
    ).hexdigest()
