"""以实际使用的构造参数描述 LangChain 向量客户端，不改变原 SDK 类。"""
from typing import Protocol, cast

import httpx
from langchain_openai import OpenAIEmbeddings as _OpenAIEmbeddings


class _EmbeddingFactory(Protocol):
    def __call__(
        self, *, model: str, openai_api_key: str, base_url: str, dimensions: int,
        check_embedding_ctx_length: bool, chunk_size: int, request_timeout: float, max_retries: int,
        model_kwargs: dict[str, str], http_client: httpx.Client | None = None,
    ) -> _OpenAIEmbeddings: ...
OpenAIEmbeddings = cast(_EmbeddingFactory, _OpenAIEmbeddings)
