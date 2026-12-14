"""LangChain 同时接受字段名和别名。这里描述本项目使用的构造参数，保留原 SDK 类与请求参数。"""
from typing import Protocol, cast

from langchain_openai import ChatOpenAI as _ChatOpenAI
from langchain_openai import OpenAIEmbeddings as _OpenAIEmbeddings


class _ChatFactory(Protocol):
    def __call__(
        self, *, model: str, base_url: str, api_key: str, temperature: float,
        reasoning_effort: str, timeout: float, max_retries: int, max_tokens: int | None = None,
    ) -> _ChatOpenAI: ...


class _EmbeddingFactory(Protocol):
    def __call__(
        self, *, model: str, openai_api_key: str, base_url: str, dimensions: int,
        check_embedding_ctx_length: bool, chunk_size: int, request_timeout: float, max_retries: int,
    ) -> _OpenAIEmbeddings: ...


ChatOpenAI = cast(_ChatFactory, _ChatOpenAI)
OpenAIEmbeddings = cast(_EmbeddingFactory, _OpenAIEmbeddings)
