"""Create the embedding client with the same model and dimensions for indexing and search."""
from typing import Protocol

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from ..db.models import EMBEDDING_DIMENSION
from .retrieval.audited_embeddings import AuditedEmbeddings


class EmbeddingSettings(Protocol):
    embedding_model: str
    chat_api_key: str
    chat_base_url: str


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
