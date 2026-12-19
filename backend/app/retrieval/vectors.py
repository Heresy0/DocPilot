"""Use the shared Milvus adapter with a dedicated contract workspace collection."""

import hashlib
import json
import os
from dataclasses import dataclass, field
from types import SimpleNamespace
from uuid import UUID

from ..core.environment import model_api_key, read_milvus_token_file, required_env
from ..db.models import EMBEDDING_DIMENSION
from .embeddings import create_embeddings
from .milvus_store import MilvusVectorStore, make_vector_records


@dataclass(slots=True)
class _EmbeddingSettings:
    chat_base_url: str
    chat_api_key: str = field(repr=False)
    embedding_model: str


@dataclass(frozen=True, slots=True)
class _VectorChunk:
    id: str
    tenant_id: UUID
    knowledge_base_id: UUID
    document_id: UUID
    vector_generation: str


class ContractVectors:
    def __init__(self, embeddings, vector_store, *, embedding_base_url, embedding_model):
        self.embeddings = embeddings
        self.vector_store = vector_store
        identity = json.dumps([
            "contract-vector-v1", vector_store.uri, vector_store.collection,
            embedding_base_url.rstrip("/"), embedding_model, EMBEDDING_DIMENSION,
        ], separators=(",", ":"))
        self.fingerprint = hashlib.sha256(identity.encode()).hexdigest()

    @classmethod
    def from_environment(cls, *, milvus_access="read"):
        mode = os.getenv("CONTRACT_VECTOR_MODE", "lexical").strip()
        if mode == "lexical":
            return None
        if mode != "milvus":
            raise RuntimeError("CONTRACT_VECTOR_MODE 必须为 lexical 或 milvus")
        if milvus_access not in {"read", "write"}:
            raise ValueError("Milvus 用途必须为 read 或 write")

        collection = required_env("CONTRACT_MILVUS_COLLECTION")
        if collection == os.getenv("MILVUS_COLLECTION", "enterprise_chunks").strip():
            raise RuntimeError("合同必须使用独立 Milvus 集合")
        token_file = os.getenv("CONTRACT_MILVUS_TOKEN_FILE", "").strip()
        if milvus_access == "write":
            token_file = os.getenv("CONTRACT_MILVUS_WRITE_TOKEN_FILE", "").strip() or token_file
        vector_store = MilvusVectorStore(SimpleNamespace(
            milvus_uri=required_env("CONTRACT_MILVUS_URI"),
            milvus_collection=collection,
            milvus_token=read_milvus_token_file(token_file) if token_file else "",
        ))
        embedding_base_url = required_env("CONTRACT_EMBEDDING_BASE_URL")
        embedding_model = required_env("CONTRACT_EMBEDDING_MODEL")
        embeddings = create_embeddings(_EmbeddingSettings(
            chat_base_url=embedding_base_url,
            chat_api_key=model_api_key("CONTRACT_EMBEDDING_API_KEY"),
            embedding_model=embedding_model,
        ))
        return cls(embeddings, vector_store, embedding_base_url=embedding_base_url,
                   embedding_model=embedding_model)

    def initialize(self):
        self.vector_store.ensure_collection()

    def embed_query(self, question):
        return self.embeddings.embed_query(question)

    def generation(self, version):
        return hashlib.sha256(f"{version.id.hex}:{self.fingerprint}".encode()).hexdigest()[:32]

    def is_ready(self, version):
        return (version.state == "ready" and version.vector_index_fingerprint == self.fingerprint
                and version.vector_indexed_at is not None)

    def index_is_complete(self, version, chunk_count):
        if chunk_count < 1:
            return False
        scope = {
            "tenant_id": str(version.tenant_id), "knowledge_base_id": str(version.knowledge_base_id),
            "document_id": str(version.id), "generation": self.generation(version),
        }
        expression = " and ".join(f"{field} == {json.dumps(value)}" for field, value in scope.items())
        return self.vector_store.count(expression) == chunk_count

    def index(self, version, chunks):
        generation = self.generation(version)
        bound_chunks = []
        for chunk in chunks:
            if (chunk.version_id, chunk.tenant_id, chunk.knowledge_base_id) != (
                version.id, version.tenant_id, version.knowledge_base_id,
            ):
                raise ValueError("分块与合同版本归属不一致")
            bound_chunks.append(_VectorChunk(
                id=chunk.id,
                tenant_id=chunk.tenant_id,
                knowledge_base_id=chunk.knowledge_base_id,
                document_id=version.id,
                vector_generation=generation,
            ))
        if not bound_chunks:
            raise ValueError("合同版本无可索引分块")
        embeddings = self.embeddings.embed_documents([chunk.text for chunk in chunks])
        # The Milvus adapter checks a strongly consistent count before returning.
        self.vector_store.upsert(make_vector_records(bound_chunks, embeddings))
        return self.fingerprint
