"""Compare the indexed text of two published contract versions and retain source spans."""

import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise

from ..db.contracts import ContractChunk, ContractVersion, select_version_chunks
from .structured import extract_structured

_MAX_CHUNKS = 2_000
_MAX_RAW_CHARACTERS = 100_000
_MAX_ALIGNMENT_PAIRS = 1_000_000
_MAX_CHANGES = 250
_MAX_OVERLAP = 60  # The current PDF worker's same-page text split overlap.
_SENTENCE_END = re.compile(r"[。!?;]+|(?<!\d)\.|\.(?!\d)")


class VersionDiffError(ValueError):
    """The selected versions cannot be safely compared."""


@dataclass(slots=True)
class _SourcePart:
    begin: int
    end: int
    chunk: ContractChunk
    offsets: list[int]


@dataclass(slots=True)
class _Text:
    unit_keys: list[str]
    boundaries: list[int]
    parts: list[_SourcePart]
    part_ends: list[int]

    def references(self, first: int, stop: int) -> list[dict]:
        if first == stop:
            return []
        begin, end = self.boundaries[first], self.boundaries[stop]
        references = []
        index = bisect_right(self.part_ends, begin)
        while index < len(self.parts):
            part = self.parts[index]
            if part.begin >= end:
                break
            raw_begin = part.offsets[max(begin - part.begin, 0)]
            raw_end = part.offsets[min(end, part.end) - part.begin - 1] + 1
            references.append({"chunk_id": part.chunk.id, "page": part.chunk.page,
                               "text": part.chunk.text[raw_begin:raw_end]})
            if part.chunk.source_kind or part.chunk.source_anchor:
                references[-1].update(source_kind=part.chunk.source_kind, source_anchor=part.chunk.source_anchor)
            index += 1
        return references


def _is_ascii_word_character(character: str) -> bool:
    return character.isascii() and character.isalnum()


def _matchable_text(raw: str) -> tuple[str, list[int]]:
    characters, offsets = [], []
    space = None
    for index, character in enumerate(raw):
        for normalized in unicodedata.normalize("NFKC", character):
            if normalized.isspace():
                space = index if space is None else space
                continue
            if (space is not None and characters and _is_ascii_word_character(characters[-1])
                    and _is_ascii_word_character(normalized)):
                characters.append(" ")
                offsets.append(space)
            characters.append(normalized)
            offsets.append(index)
            space = None
    return "".join(characters), offsets


def _same_page_overlap(previous: str, following: str) -> int:
    # No source offsets are stored for old chunks. Short repeats are kept as text.
    if len(previous) < 2 * _MAX_OVERLAP:
        return 0
    for size in range(min(_MAX_OVERLAP, len(following) - 1), 15, -1):
        if previous.endswith(following[:size]):
            return size
    return 0


def _version_text(chunks: list[ContractChunk]) -> _Text:
    if len(chunks) > _MAX_CHUNKS or sum(len(chunk.text) for chunk in chunks) > _MAX_RAW_CHARACTERS:
        raise VersionDiffError("合同正文超出一次版本差异比较支持的大小。")
    text_parts, source_parts = [], []
    position = 0
    previous, previous_page = "", None
    for chunk in chunks:
        text, offsets = _matchable_text(chunk.text)
        if not text:
            continue
        overlap = _same_page_overlap(previous, text) if chunk.page is not None and chunk.page == previous_page else 0
        previous, previous_page = text, chunk.page
        text = text[overlap:]
        if (not overlap and text_parts and _is_ascii_word_character(text_parts[-1][-1])
                and _is_ascii_word_character(text[0])):
            # The PDF parser strips the whitespace around each stored chunk.
            # Keep a word boundary without attributing a synthetic byte to either source.
            text_parts.append(" ")
            position += 1
        stop = position + len(text)
        source_parts.append(_SourcePart(position, stop, chunk, offsets[overlap:]))
        text_parts.append(text)
        position = stop

    text = "".join(text_parts)
    if not text:
        raise VersionDiffError("选中的版本没有可供比较的正文。")
    boundaries = [0]
    boundaries.extend(match.end() for match in _SENTENCE_END.finditer(text))
    if boundaries[-1] != len(text):
        boundaries.append(len(text))
    keys = [text[left:right] for left, right in pairwise(boundaries)]
    return _Text(keys, boundaries, source_parts, [part.end for part in source_parts])


_MEANING = ("subject", "condition", "action", "stage", "period", "period_unit", "notice_period", "notice_unit",
            "ratio_percent", "calculation_base", "frequency", "renewal_mode")


def _meaning_changes(old, new):
    """Compare inferred fields. Never align two ambiguous installments by ordinal alone."""
    groups = defaultdict(lambda: ([], []))
    for side, chunks in enumerate((old, new)):
        for item in extract_structured(chunks)["clauses"]:
            groups[(item["topic"], item.get("stage"))][side].append(item)

    def signature(item):
        return tuple(item.get(name) for name in _MEANING)

    result = []
    for (topic, _), (left, right) in groups.items():
        unmatched = []
        available = defaultdict(list)
        for item in right:
            available[signature(item)].append(item)
        for item in left:
            candidates = available.get(signature(item))
            if candidates:
                candidates.pop()
            else:
                unmatched.append(item)
        remaining = [item for matches in available.values() for item in matches]
        if len(unmatched) == len(remaining) == 1:
            before, after = unmatched[0], remaining[0]
            changed = [key for key in _MEANING if before.get(key) != after.get(key)]
            result.append({"topic": topic, "kind": "modified", "fields": changed, "old": before, "new": after})
        else:
            result.extend({"topic": topic, "kind": "removed", "fields": [], "old": item, "new": None}
                          for item in unmatched)
            result.extend({"topic": topic, "kind": "added", "fields": [], "old": None, "new": item}
                          for item in remaining)
        if len(result) > _MAX_CHANGES:
            raise VersionDiffError("条款变更过多，超出一次版本差异比较支持的大小。")
    return result


def _admitted_chunks(session, version):
    chunks = list(session.scalars(select_version_chunks(version).limit(_MAX_CHUNKS + 1)))
    for chunk in chunks:
        if version.file_format == "docx":
            anchor = chunk.source_anchor or {}
            if (chunk.source_kind != "docx" or chunk.page is not None or
                    not ((anchor.get("kind") == "paragraph" and anchor.get("paragraph")) or
                         (anchor.get("kind") == "table_row" and anchor.get("table") and anchor.get("row")))):
                raise VersionDiffError("DOCX 原文缺少有效的段落或表格位置。")
        elif chunk.source_kind == "pdf_ocr" and not version.reviewed_at:
            raise VersionDiffError("OCR 页尚未复核。")
        elif chunk.page is None or chunk.page <= 0:
            raise VersionDiffError("PDF 原文缺少页码。")
    return chunks


def compare_versions(session, old_version: ContractVersion, new_version: ContractVersion) -> dict:
    """Return added, removed and replaced blocks of normalized, indexed text.

    The caller authorizes both versions before passing them here. Page reflow and
    line spacing compare equal. Word boundaries, case and punctuation remain
    significant. A change of sentence order can appear as a removal and an
    addition.
    """
    scope = lambda version: (version.tenant_id, version.knowledge_base_id, version.contract_id)
    if old_version.id == new_version.id or scope(old_version) != scope(new_version):
        raise VersionDiffError("请选择同一合同的两个不同版本。")
    if any(version.state != "ready" for version in (old_version, new_version)):
        raise VersionDiffError("版本差异比较需要两个已发布版本。")
    if any(version.file_format not in ("pdf", "docx") for version in (old_version, new_version)):
        raise VersionDiffError("版本差异比较支持 PDF 和 DOCX。")

    before, after = (_admitted_chunks(session, version) for version in (old_version, new_version))
    old, new = _version_text(before), _version_text(after)
    if old.unit_keys != new.unit_keys and len(old.unit_keys) * len(new.unit_keys) > _MAX_ALIGNMENT_PAIRS:
        raise VersionDiffError("合同分句过多，超出一次版本差异比较支持的大小。")

    types = {"insert": "added", "delete": "removed", "replace": "modified"}
    counts = {"added": 0, "removed": 0, "modified": 0}
    changes = []
    matcher = SequenceMatcher(a=old.unit_keys, b=new.unit_keys)
    for opcode, old_begin, old_end, new_begin, new_end in matcher.get_opcodes():
        if opcode == "equal":
            continue
        if len(changes) >= _MAX_CHANGES:
            raise VersionDiffError("文字变更过多，超出一次版本差异比较支持的大小。")
        kind = types[opcode]
        counts[kind] += 1
        changes.append({"kind": kind, "old": old.references(old_begin, old_end),
                        "new": new.references(new_begin, new_end)})
    return {"old_version_id": old_version.id, "new_version_id": new_version.id,
            "counts": counts, "changes": changes, "term_changes": _meaning_changes(before, after),
            "includes_reviewed_ocr": any(v.reviewed_at is not None for v in (old_version, new_version))}
