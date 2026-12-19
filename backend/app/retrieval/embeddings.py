"""索引与检索使用相同的向量模型和维度。"""
import os
from typing import Protocol

import httpx
from langchain_core.embeddings import Embeddings

from ..db.models import EMBEDDING_DIMENSION
from .audited_embeddings import AuditedEmbeddings
from .model_clients import OpenAIEmbeddings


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
        model_kwargs={"encoding_format": "float"} if os.getenv("CONTRACT_EMBEDDING_API_KEY_FILE") else {},
        http_client=(httpx.Client(trust_env=False, follow_redirects=False)
                     if os.getenv("CONTRACT_EMBEDDING_API_KEY_FILE") else None),
    ))
