# 把解析后的文档分块写入关键词检索和向量检索所需的存储，并在 SQL 中切换当前索引。
import hashlib
import json
import mimetypes
from collections.abc import Sequence
from math import isfinite
from pathlib import Path
from uuid import UUID, uuid4

from langchain_core.embeddings import Embeddings
from langchain_core.documents import Document
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from ..audit_service import AuditService
from ..knowledge.keyword_tokenizer import build_keyword_text
from ..documents.policy_metadata import enrich_chunks
from ..documents.chunk_quality import summarize_quality
from ..documents.file_splitter import split_file
from ..documents.ocr_review import review_revision
from ..documents.parent_chunks import publish_parents
from ..documents.publication import apply_index_publication

from ..config import Settings
from ..model_usage import audited_scope
from ..db.models import (
    EMBEDDING_DIMENSION,
    DocumentChunk,
    KnowledgeBase,
    KnowledgeDocument,
    Tenant,
)
from ..knowledge.rag import (
    CHUNKING_VERSION,
    calculate_file_hash,
    calculate_source_id,
    create_embeddings,
)
from ..security.retrieval_scope import RetrievalScope
from ..knowledge.retrieval.milvus_store import MilvusVectorStore, make_vector_records
from .vector_sync_service import enqueue_vector_delete


class DocumentCandidateNotFound(LookupError):
    """候选文件对应的文档不存在。"""


class StaleDocumentCandidate(RuntimeError):
    """候选文件的目标版本已经失效。"""


class DocumentIndexingService:
    """先写入 Milvus 候选版本，再事务发布 SQL 当前版本。"""

    def __init__(
        self,
        *,
        session: Session,
        settings: Settings,
        embeddings: Embeddings | None = None,
        vector_store=None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._vector_store = vector_store or MilvusVectorStore(settings)
        self._embeddings = (
            embeddings or create_embeddings(settings)
        )

    # 命令行批量入库入口，按原件路径识别文档。返回新写入分块数，当前索引可复用时返回 0。
    @audited_scope
    def index_file(
        self,
        *,
        file_path: str | Path,
        scope: RetrievalScope,
        created_by_user_id: UUID,
    ) -> int:
        path = Path(file_path).resolve()
        file_hash = calculate_file_hash(path)
        file_size_bytes = path.stat().st_size
        source_id = calculate_source_id(path)

        try:
            current = self._is_current(
                scope=scope,
                source_id=source_id,
                file_hash=file_hash,
            )
        finally:
            # 结束只读事务，避免调用外部模型期间占用事务。
            self._session.rollback()

        if current:
            try:
                document = self._find_document(
                    scope=scope,
                    source_id=source_id,
                )
                if (
                    document is not None
                    and document.file_size_bytes
                    != file_size_bytes
                ):
                    document.file_size_bytes = (
                        file_size_bytes
                    )
                    self._session.commit()
                else:
                    self._session.rollback()
            except Exception:
                self._session.rollback()
                raise
            return 0

        chunks, validated_embeddings = (
            self._prepare_chunks(
                path=path,
                document_name=path.stem,
                source=str(path),
            )
        )

        try:
            self._lock_tenant(scope)
            document = self._find_document(
                scope=scope,
                source_id=source_id,
            )

            if document is None:
                document = KnowledgeDocument(
                    tenant_id=scope.tenant_id,
                    knowledge_base_id=(
                        scope.knowledge_base_id
                    ),
                    created_by_user_id=(
                        created_by_user_id
                    ),
                    source_id=source_id,
                    file_name=path.name,
                    storage_uri=path.as_uri(),
                    mime_type=(
                        mimetypes.guess_type(path.name)[0]
                        or "application/octet-stream"
                    ),
                    content_hash=file_hash,
                    file_size_bytes=file_size_bytes,
                    status="pending",
                    version=1,
                    metadata_json={},
                )
                self._session.add(document)
                self._session.flush()

            else:
                document.created_by_user_id = (
                    created_by_user_id
                )
                document.file_name = path.name
                document.storage_uri = path.as_uri()
                document.mime_type = (
                    mimetypes.guess_type(path.name)[0]
                    or "application/octet-stream"
                )
                document.content_hash = file_hash
                document.file_size_bytes = file_size_bytes
                document.status = "pending"
                document.version += 1
                document.last_error = None
                self._session.flush()

            self._retire_generations(scope=scope, document_id=document.id)
            self._session.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id
                    == scope.tenant_id,
                    DocumentChunk.knowledge_base_id
                    == scope.knowledge_base_id,
                    DocumentChunk.document_id
                    == document.id,
                )
            )

            new_chunks = self._build_chunk_records(
                chunks=chunks,
                embeddings=validated_embeddings,
                scope=scope,
                document_id=document.id,
                source_id=source_id,
                file_hash=file_hash,
            )

            # 检索只接受 SQL 记录中的当前向量批次，候选向量要等事务提交后才进入检索范围。
            self._vector_store.upsert(make_vector_records(new_chunks, validated_embeddings))
            self._session.add_all(new_chunks)

            document.status = "ready"
            document.metadata_json = {
                **dict(document.metadata_json),
                "policy": self._document_policy(chunks, document),
                "quality": summarize_quality(chunks),
                "ocr_review_revision": review_revision(file_hash),
                "chunk_count": len(new_chunks),
                "chunking_version": CHUNKING_VERSION,
                "embedding_model": (
                    self._settings.embedding_model
                ),
            }

            publish_parents(self._session, document, new_chunks)
            self._apply_publication_policy(document)
            self._session.commit()

        except Exception:
            self._session.rollback()
            raise

        return len(new_chunks)

    # 上传 Worker 的入库入口。任务给出已有文档 ID 和目标版本，成功时用候选分块替换当前索引。
    @audited_scope
    def index_document_candidate(
        self,
        *,
        file_path: str | Path,
        scope: RetrievalScope,
        document_id: UUID,
        created_by_user_id: UUID,
        target_version: int,
        candidate_file_name: str,
        candidate_mime_type: str,
        candidate_content_hash: str,
        final_storage_uri: str,
        manufacturing_review_required: bool = False,
    ) -> int:
        """把暂存候选文件写入指定文档和目标版本。"""
        if target_version < 1:
            raise ValueError(
                "target_version 必须大于等于 1"
            )

        candidate_values = {
            "candidate_file_name": candidate_file_name,
            "candidate_mime_type": candidate_mime_type,
            "candidate_content_hash": (
                candidate_content_hash
            ),
            "final_storage_uri": final_storage_uri,
        }

        if any(
            not value.strip()
            for value in candidate_values.values()
        ):
            raise ValueError(
                "候选文件信息不能为空"
            )

        path = Path(file_path).resolve()
        actual_hash = calculate_file_hash(path)

        if actual_hash != candidate_content_hash:
            raise ValueError(
                "暂存文件内容哈希不匹配"
            )

        try:
            document = self._find_document_by_id(
                scope=scope,
                document_id=document_id,
            )

            if document is None:
                raise DocumentCandidateNotFound(
                    "待索引文档不存在"
                )

            current = self._candidate_is_current(
                document=document,
                target_version=target_version,
                manufacturing_review_required=manufacturing_review_required,
                candidate_file_name=(
                    candidate_file_name
                ),
                candidate_mime_type=(
                    candidate_mime_type
                ),
                candidate_content_hash=(
                    candidate_content_hash
                ),
                final_storage_uri=final_storage_uri,
            )

            if not current:
                self._validate_candidate_version(
                    document=document,
                    target_version=target_version,
                    candidate_file_name=(
                        candidate_file_name
                    ),
                    candidate_mime_type=(
                        candidate_mime_type
                    ),
                    candidate_content_hash=(
                        candidate_content_hash
                    ),
                    final_storage_uri=(
                        final_storage_uri
                    ),
                )

        finally:
            # 切分和嵌入期间不持有数据库事务。
            self._session.rollback()

        if current:
            return 0

        chunks, validated_embeddings = (
            self._prepare_chunks(
                path=path,
                document_name=(
                    Path(candidate_file_name).stem
                ),
                source=final_storage_uri,
            )
        )

        # 切分和嵌入期间释放文档事务，发布前持锁复核候选的目标版本。
        try:
            self._lock_tenant(scope)
            document = self._session.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.tenant_id
                    == scope.tenant_id,
                    KnowledgeDocument.knowledge_base_id
                    == scope.knowledge_base_id,
                    KnowledgeDocument.id
                    == document_id,
                )
                .with_for_update()
            )

            if document is None:
                raise DocumentCandidateNotFound(
                    "待索引文档不存在"
                )

            if self._candidate_is_current(
                document=document,
                target_version=target_version,
                manufacturing_review_required=manufacturing_review_required,
                candidate_file_name=(
                    candidate_file_name
                ),
                candidate_mime_type=(
                    candidate_mime_type
                ),
                candidate_content_hash=(
                    candidate_content_hash
                ),
                final_storage_uri=final_storage_uri,
            ):
                self._session.rollback()
                return 0

            self._validate_candidate_version(
                document=document,
                target_version=target_version,
                candidate_file_name=(
                    candidate_file_name
                ),
                candidate_mime_type=(
                    candidate_mime_type
                ),
                candidate_content_hash=(
                    candidate_content_hash
                ),
                final_storage_uri=final_storage_uri,
            )

            new_chunks = self._build_chunk_records(
                chunks=chunks,
                embeddings=validated_embeddings,
                scope=scope,
                document_id=document.id,
                source_id=document.source_id,
                file_hash=candidate_content_hash,
            )

            self._retire_generations(scope=scope, document_id=document.id)
            self._session.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id
                    == scope.tenant_id,
                    DocumentChunk.knowledge_base_id
                    == scope.knowledge_base_id,
                    DocumentChunk.document_id
                    == document.id,
                )
            )
            # 检索只接受 SQL 记录中的当前向量批次，候选向量要等事务提交后才进入检索范围。
            self._vector_store.upsert(make_vector_records(new_chunks, validated_embeddings))
            self._session.add_all(new_chunks)

            document.created_by_user_id = (
                created_by_user_id
            )
            document.file_name = candidate_file_name
            document.storage_uri = final_storage_uri
            document.mime_type = candidate_mime_type
            document.content_hash = (
                candidate_content_hash
            )
            document.status = "ready"
            document.version = target_version
            document.last_error = None
            document.metadata_json = {
                **dict(document.metadata_json),
                "policy": self._document_policy(chunks, document),
                "quality": summarize_quality(chunks),
                "ocr_review_revision": review_revision(candidate_content_hash),
                "chunk_count": len(new_chunks),
                "chunking_version": CHUNKING_VERSION,
                "embedding_model": (
                    self._settings.embedding_model
                ),
            }
            if manufacturing_review_required:
                document.metadata_json = {**document.metadata_json, "manufacturing_review_required": True}

            publish_parents(self._session, document, new_chunks)
            self._apply_publication_policy(document)
            self._session.commit()

        except Exception:
            self._session.rollback()
            raise

        return len(new_chunks)

    def _apply_publication_policy(self, document: KnowledgeDocument) -> None:
        if document.knowledge_base_id in getattr(self._settings, "manufacturing_publisher_kb_ids", ()):
            document.metadata_json = {**document.metadata_json, "manufacturing_review_required": True}
        mode = self._session.scalar(select(KnowledgeBase.publication_mode).where(
            KnowledgeBase.tenant_id == document.tenant_id,
            KnowledgeBase.id == document.knowledge_base_id,
            KnowledgeBase.status == "active",
        ))
        if apply_index_publication(document, automatic=mode == "auto"):
            AuditService(self._session).add(
                tenant_id=document.tenant_id, actor_user_id=None, knowledge_base_id=document.knowledge_base_id,
                action="document.publication_changed", resource_type="document",
                resource_id=document.id, outcome="success",
                details={"document_version": document.version, "reason": "automatic"},
            )

    def _lock_tenant(self, scope):
        tenant = self._session.scalar(select(Tenant).where(Tenant.id == scope.tenant_id).with_for_update())
        if tenant is None:
            raise DocumentCandidateNotFound("租户不存在")

    def _retire_generations(self, *, scope, document_id):
        # 旧向量批次的删除任务与 SQL 版本切换同事务提交，由同步 Worker 清理。
        generations = self._session.scalars(select(DocumentChunk.vector_generation).where(
            DocumentChunk.tenant_id == scope.tenant_id, DocumentChunk.knowledge_base_id == scope.knowledge_base_id,
            DocumentChunk.document_id == document_id).distinct()).all()
        for generation in generations:
            enqueue_vector_delete(self._session, scope=scope, document_id=document_id, generation=generation)

    def _find_document(
        self,
        *,
        scope: RetrievalScope,
        source_id: str,
    ) -> KnowledgeDocument | None:
        return self._session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id
                == scope.tenant_id,
                KnowledgeDocument.knowledge_base_id
                == scope.knowledge_base_id,
                KnowledgeDocument.source_id
                == source_id,
            )
        )

    def _find_document_by_id(
        self,
        *,
        scope: RetrievalScope,
        document_id: UUID,
    ) -> KnowledgeDocument | None:
        return self._session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id
                == scope.tenant_id,
                KnowledgeDocument.knowledge_base_id
                == scope.knowledge_base_id,
                KnowledgeDocument.id == document_id,
            )
        )

    @staticmethod
    def _document_policy(chunks, document):
        policy = dict(chunks[0].metadata.get("policy", {}))
        previous = document.metadata_json.get("policy", {})
        if isinstance(previous, dict):
            for key in ("rule_scope", "supersedes"):
                if key in previous:
                    policy[key] = previous[key]
        return policy

    def _is_current(
        self,
        *,
        scope: RetrievalScope,
        source_id: str,
        file_hash: str,
    ) -> bool:
        document = self._find_document(
            scope=scope,
            source_id=source_id,
        )

        if (
            document is None
            or document.status != "ready"
            or document.content_hash != file_hash
        ):
            return False

        metadata = dict(document.metadata_json)

        if (
            metadata.get("chunking_version")
            != CHUNKING_VERSION
            or metadata.get("ocr_review_revision") != review_revision(file_hash)
            or metadata.get("embedding_model")
            != self._settings.embedding_model
        ):
            return False

        expected_count = metadata.get("chunk_count")

        if (
            not isinstance(expected_count, int)
            or isinstance(expected_count, bool)
            or expected_count < 1
        ):
            return False

        actual_count = self._session.scalar(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.tenant_id
                == scope.tenant_id,
                DocumentChunk.knowledge_base_id
                == scope.knowledge_base_id,
                DocumentChunk.document_id
                == document.id,
            )
        )

        return actual_count == expected_count and self._current_vectors_complete(document, expected_count)

    def _candidate_is_current(
        self,
        *,
        document: KnowledgeDocument,
        target_version: int,
        candidate_file_name: str,
        candidate_mime_type: str,
        candidate_content_hash: str,
        final_storage_uri: str,
        manufacturing_review_required: bool,
    ) -> bool:
        if (
            document.status != "ready"
            or document.version != target_version
            or not self._candidate_identity_matches(
                document=document,
                candidate_file_name=(
                    candidate_file_name
                ),
                candidate_mime_type=(
                    candidate_mime_type
                ),
                candidate_content_hash=(
                    candidate_content_hash
                ),
                final_storage_uri=final_storage_uri,
            )
        ):
            return False

        metadata = dict(document.metadata_json)

        if (
            (manufacturing_review_required and metadata.get("manufacturing_review_required") is not True)
            or metadata.get("chunking_version")
            != CHUNKING_VERSION
            or metadata.get("ocr_review_revision") != review_revision(candidate_content_hash)
            or metadata.get("embedding_model")
            != self._settings.embedding_model
        ):
            return False

        expected_count = metadata.get("chunk_count")

        if (
            not isinstance(expected_count, int)
            or isinstance(expected_count, bool)
            or expected_count < 1
        ):
            return False

        actual_count = self._session.scalar(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.tenant_id
                == document.tenant_id,
                DocumentChunk.knowledge_base_id
                == document.knowledge_base_id,
                DocumentChunk.document_id
                == document.id,
            )
        )

        return actual_count == expected_count and self._current_vectors_complete(document, expected_count)

    def _current_vectors_complete(self, document, expected_count):
        generations = self._session.scalars(select(DocumentChunk.vector_generation).where(
            DocumentChunk.tenant_id == document.tenant_id,
            DocumentChunk.knowledge_base_id == document.knowledge_base_id,
            DocumentChunk.document_id == document.id).distinct()).all()
        if len(generations) != 1:
            return False
        expression = ' and '.join(f'{key} == {json.dumps(value)}' for key, value in {
            "tenant_id": str(document.tenant_id), "knowledge_base_id": str(document.knowledge_base_id),
            "document_id": str(document.id), "generation": generations[0],
        }.items())
        return self._vector_store.count(expression) == expected_count

    def _validate_candidate_version(
        self,
        *,
        document: KnowledgeDocument,
        target_version: int,
        candidate_file_name: str,
        candidate_mime_type: str,
        candidate_content_hash: str,
        final_storage_uri: str,
    ) -> None:
        if document.version == target_version:
            if self._candidate_identity_matches(
                document=document,
                candidate_file_name=(
                    candidate_file_name
                ),
                candidate_mime_type=(
                    candidate_mime_type
                ),
                candidate_content_hash=(
                    candidate_content_hash
                ),
                final_storage_uri=final_storage_uri,
            ):
                return

            raise StaleDocumentCandidate(
                "目标版本已经被其他候选文件占用"
            )

        if document.version != target_version - 1:
            raise StaleDocumentCandidate(
                "索引任务版本已经过期"
            )

    @staticmethod
    def _candidate_identity_matches(
        *,
        document: KnowledgeDocument,
        candidate_file_name: str,
        candidate_mime_type: str,
        candidate_content_hash: str,
        final_storage_uri: str,
    ) -> bool:
        return (
            document.file_name == candidate_file_name
            and document.mime_type
            == candidate_mime_type
            and document.content_hash
            == candidate_content_hash
            and document.storage_uri
            == final_storage_uri
        )

    def _prepare_chunks(
        self,
        *,
        path: Path,
        document_name: str,
        source: str,
    ) -> tuple[list[Document], list[list[float]]]:
        chunks = split_file(
            path,
            document_name=document_name,
        )

        if not chunks:
            raise ValueError(
                f"文档没有可索引的内容：{path}"
            )

        enrich_chunks(chunks, document_name)

        # 解析器记录的是读入路径，引用元数据统一使用调用方提供的正式来源。
        for chunk in chunks:
            chunk.metadata["source"] = source
            chunk.metadata["document_name"] = (
                document_name
            )

        embeddings = self._embeddings.embed_documents([
            chunk.page_content
            for chunk in chunks
        ])

        if len(embeddings) != len(chunks):
            raise RuntimeError(
                "嵌入结果数量与文档分块数量不一致"
            )

        validated_embeddings = [
            self._validate_embedding(embedding)
            for embedding in embeddings
        ]

        return chunks, validated_embeddings

    def _build_chunk_records(
        self,
        *,
        chunks: Sequence[Document],
        embeddings: Sequence[Sequence[float]],
        scope: RetrievalScope,
        document_id: UUID,
        source_id: str,
        file_hash: str,
    ) -> list[DocumentChunk]:
        records: list[DocumentChunk] = []
        generation = uuid4().hex

        for index, (
            chunk,
            embedding,
        ) in enumerate(zip(chunks, embeddings)):
            content_hash = hashlib.sha256(
                chunk.page_content.encode("utf-8")
            ).hexdigest()

            parent_key = chunk.metadata.get(
                "parent_key",
                index,
            )
            parent_id = hashlib.sha256(
                (
                    f"{scope.tenant_id}:"
                    f"{scope.knowledge_base_id}:"
                    f"{source_id}:"
                    f"{file_hash}:"
                    f"{parent_key}"
                ).encode("utf-8")
            ).hexdigest()

            chunk_id = hashlib.sha256(
                (
                    f"{scope.tenant_id}:"
                    f"{scope.knowledge_base_id}:"
                    f"{source_id}:"
                    f"{file_hash}:"
                    f"{CHUNKING_VERSION}:"
                    f"{index}:"
                    f"{content_hash}"
                ).encode("utf-8")
            ).hexdigest()

            records.append(
                DocumentChunk(
                    id=chunk_id,
                    tenant_id=scope.tenant_id,
                    knowledge_base_id=(
                        scope.knowledge_base_id
                    ),
                    document_id=document_id,
                    chunk_index=index,
                    content=chunk.page_content,
                    keyword_text=build_keyword_text(chunk.page_content),
                    content_hash=content_hash,
                    parent_id=parent_id,
                    chunking_version=CHUNKING_VERSION,
                    embedding_model=(
                        self._settings.embedding_model
                    ),
                    vector_generation=generation,
                    metadata_json=dict(chunk.metadata),
                )
            )

        return records

    @staticmethod
    def _validate_embedding(
        values: Sequence[float],
    ) -> list[float]:
        if len(values) != EMBEDDING_DIMENSION:
            raise ValueError(
                "文档向量维度必须为"
                f"{EMBEDDING_DIMENSION}"
            )

        result: list[float] = []

        for value in values:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(float(value))
            ):
                raise ValueError(
                    "文档向量只能包含有限数值"
                )

            result.append(float(value))

        return result
