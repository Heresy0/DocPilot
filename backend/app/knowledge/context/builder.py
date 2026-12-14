from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from langchain_core.documents import Document

from ...documents.policy_metadata import policy_label
from ...evaluation.trace import record_context_selection
from ..retrieval.evidence_quality import evidence_role, prioritize_content
from .parent_selection import select_parent_context
from .selection import select_context_chunks, source_key


# 单个文档证据及其引用锚点，供正文引用、校验和原文预览使用。
@dataclass(frozen=True)
class ContextItem:
    citation_id: str
    content: str
    source: str
    document_id: str | None
    document_name: str
    section_path: str
    chunk_id: str | None
    rerank_score: float | None
    knowledge_base_id: str | None = None
    knowledge_base_name: str | None = None
    policy: dict | None = None
    evidence_role: str = "content"
    quality: dict | None = None
    parser: str | None = None
    cleaning_version: str | None = None
    matched_incident_ids: tuple[str, ...] = ()
    parent_id: str | None = None


# 同时保存供模型阅读的文本与供校验器核对的结构化证据。
@dataclass(frozen=True)
class BuiltContext:
    text: str
    items: list[ContextItem]
    total_characters: int
    incomplete_reason: str | None = None

    @classmethod
    def empty(cls) -> BuiltContext:
        return cls(
            text="",
            items=[],
            total_characters=0,
        )


# 按文本与来源预算选取证据，再生成本轮提示上下文和引用清单。
class ContextBuilder:
    """Apply source balancing only to multi-source evidence; always bound text."""
    def __init__(
        self,
        *,
        max_characters: int = 12000,
        max_chunks_per_source: int = 4,
        parent_selector=None,
    ) -> None:
        if max_characters < 1:
            raise ValueError("max_characters必须大于0")

        if max_chunks_per_source < 1:
            raise ValueError(
                "max_chunks_per_source必须大于0"
            )

        self.max_characters = max_characters
        self.max_chunks_per_source = max_chunks_per_source
        self.parent_selector = parent_selector

    def build(
        self, documents: list[Document], *, question: str = "",
    ) -> BuiltContext:
        if not documents:
            return BuiltContext.empty()

        supplied = documents
        documents = prioritize_content(self._deduplicate(documents), question=question)
        def address(document):
            return str(document.id or document.metadata.get("chunk_id") or "")
        retained_objects = {id(document) for document in documents}
        exclusions = [{"chunk_id": address(document), "reason": "duplicate_or_empty"}
                      for document in supplied if id(document) not in retained_objects]
        documents = [select_parent_context(document, question) for document in documents]
        candidate_count = len(documents)
        sources = {source_key(document) for document in documents}
        single_source = len(sources) == 1 and "未知来源" not in sources
        # 有多个来源时，按来源设限有助于保留不同来源的内容。
        # 来源不明时仍使用保守限额。即使所有候选属于同一个已知来源，
        # 下方的文本预算也继续适用。
        source_limit = len(documents) if single_source else self.max_chunks_per_source
        before_source_limit = documents
        documents, reservations = select_context_chunks(
            documents, question=question, max_per_source=source_limit,
        )
        retained_objects = {id(document) for document in documents}
        exclusions.extend({"chunk_id": address(document), "reason": "per_source_limit"}
                          for document in before_source_limit if id(document) not in retained_objects)
        items: list[ContextItem] = []
        rendered_blocks: list[str] = []
        source_counts: dict[str, int] = {}
        used_characters = 0
        incomplete_reason = None
        parent_selections = []

        for document in documents:
            content = document.page_content.strip()

            if not content:
                continue

            metadata = document.metadata
            source = str(metadata.get("source", "未知来源"))
            logical_source = source_key(document)
            count = source_counts.get(logical_source, 0)

            if count >= source_limit:
                continue

            document_name = str(
                metadata.get("document_name")
                or Path(source).stem
                or "未知文档"
            )
            section_path = str(
                metadata.get("section_path")
                or "未标注章节"
            )
            # 按实际纳入的顺序分配本轮引用号，提示正文与校验清单共用该编号。
            citation_id = f"资料{len(items) + 1}"
            knowledge_base_label = (
                f"知识库：{metadata['knowledge_base_name']}\n" if metadata.get("knowledge_base_name") else ""
            )
            policy = metadata.get("policy", {})
            label = policy_label(policy)
            policy_header = f"适用性：{label}\n" if label else ""
            prefix = (
                f"[{citation_id}]\n"
                f"{knowledge_base_label}"
                f"文档：{document_name}\n"
                f"章节：{section_path}\n"
                f"{policy_header}"
                + (f"检索命中章节：{metadata['matched_child_section']}（父块其余内容须核对适用性）\n"
                   if metadata.get('matched_child_section') and metadata.get('parent_id') else "")
                +
                "内容："
            )
            separator_size = 2 if rendered_blocks else 0
            available_content_size = (
                self.max_characters
                - used_characters
                - separator_size
                - len(prefix)
            )

            if available_content_size < 1:
                exclusions.append({"chunk_id": address(document), "reason": "character_budget_exhausted"})
                if metadata.get("chunk_type") == "parent":
                    incomplete_reason = "parent_context_budget_incomplete"
                continue

            if len(content) > available_content_size:
                if metadata.get("chunk_type") == "parent":
                    # 父块只采用选出的完整正文片段，仍放不下就标记证据不完整。
                    if self.parent_selector is not None:
                        document = self.parent_selector.select(document, question=question,
                                                               max_characters=available_content_size)
                    parent_selections.append(dict(chunk_id=address(document), **document.metadata["parent_selection"]))
                    content = document.page_content.strip()
                    if len(content) > available_content_size:
                        exclusions.append({"chunk_id": address(document), "reason": "complete_parent_exceeds_remaining_budget"})
                        incomplete_reason = "parent_context_budget_incomplete"
                        continue
                # 后续长块不能挤掉排名更高的已选内容。
                elif rendered_blocks:
                    exclusions.append({"chunk_id": address(document), "reason": "whole_block_exceeds_remaining_budget"})
                    continue
                else:
                    content = self._truncate_content(content, available_content_size)
            elif metadata.get("chunk_type") == "parent":
                parent_selections.append(dict(chunk_id=address(document), **metadata["parent_selection"]))

            if not content:
                continue

            chunk_id = (
                getattr(document, "id", None)
                or metadata.get("chunk_id")
                or metadata.get("chunk_content_hash")
            )
            rerank_score = metadata.get("rerank_score")
            item = ContextItem(
                citation_id=citation_id,
                content=content,
                source=source,
                document_id=(
                    str(metadata["document_id"])
                    if metadata.get("document_id")
                    is not None
                    else None
                ),
                document_name=document_name,
                section_path=section_path,
                chunk_id=(
                    str(chunk_id)
                    if chunk_id is not None
                    else None
                ),
                rerank_score=(
                    float(rerank_score)
                    if isinstance(rerank_score, (int, float))
                    and not isinstance(rerank_score, bool)
                    else None
                ),
                knowledge_base_id=metadata.get("knowledge_base_id"),
                knowledge_base_name=metadata.get("knowledge_base_name"),
                policy=policy,
                evidence_role=evidence_role(document),
                quality=metadata.get("quality"),
                parser=metadata.get("parser"),
                cleaning_version=metadata.get("cleaning_version"),
                matched_incident_ids=tuple(metadata.get('matched_incident_ids') or ()),
                parent_id=metadata.get('parent_id'),
            )
            rendered_block = f"{prefix}{content}"

            items.append(item)
            rendered_blocks.append(rendered_block)
            source_counts[logical_source] = count + 1
            used_characters += separator_size + len(rendered_block)

        record_context_selection({
            "candidate_count": candidate_count, "source_limited_count": len(documents),
            "selected_count": len(items), "selected_characters": used_characters,
            "exclusions": exclusions,
            "max_characters": self.max_characters, "max_chunks_per_source": self.max_chunks_per_source,
            "source_limit_applied": not single_source,
            "reservations": [dict(row, included=any(item.chunk_id == row["chunk_id"] for item in items))
                          for row in reservations],
            "incomplete_reason": incomplete_reason,
            "parent_selections": parent_selections,
        })
        if not items:
            return BuiltContext(text="", items=[], total_characters=0, incomplete_reason=incomplete_reason)

        context_text = "\n\n".join(rendered_blocks)

        return BuiltContext(
            text=context_text,
            items=items,
            total_characters=len(context_text),
            incomplete_reason=incomplete_reason,
        )

    def _deduplicate(
        self,
        documents: list[Document],
    ) -> list[Document]:
        results: list[Document] = []
        seen: set[tuple[str, str]] = set()

        for document in documents:
            content = document.page_content.strip()

            if not content:
                continue

            content_key = str(
                document.metadata.get("chunk_content_hash")
                or self._content_hash(content)
            )
            # 不同业务版本中的同一句条款要分别保留为证据。
            key = (content_key, policy_label(document.metadata.get("policy")))

            if key in seen:
                continue

            seen.add(key)
            results.append(document)

        return results

    @staticmethod
    def _content_hash(content: str) -> str:
        normalized = re.sub(r"\s+", "", content).lower()

        return hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _truncate_content(
        content: str,
        max_characters: int,
    ) -> str:
        if max_characters < 1:
            return ""

        if len(content) <= max_characters:
            return content

        truncated = content[:max_characters]
        positions = [
            truncated.rfind(separator)
            for separator in ("。", "！", "？", "\n")
        ]
        safe_position = max(positions)

        if safe_position >= max_characters // 2:
            return truncated[: safe_position + 1]

        return truncated
