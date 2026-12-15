"""Return adjacent evidence from the same published version."""

from fastapi import HTTPException

from ..db.contracts import select_version_chunks


def chunk_source(chunk):
    return {
        "chunk_id": chunk.id,
        "text": chunk.text,
        "page": chunk.page,
        "source_kind": chunk.source_kind,
        "source_anchor": chunk.source_anchor,
    }


def parent_chunks(database, version, chunk_id, *, parts=None):
    """Rebuild the same physical page or contiguous DOCX section, never another version."""
    if parts is None:
        parts = list(database.scalars(select_version_chunks(version)))
    index = next((i for i, p in enumerate(parts) if p.id == chunk_id), None)
    if index is None:
        raise HTTPException(404, "无权读取或原文位置不存在。")
    hit = parts[index]

    def key(chunk):
        if chunk.page is not None:
            return ("page", chunk.page)
        anchor = chunk.source_anchor or {}
        if anchor.get("section"):
            return ("section", anchor["section"])
        if anchor.get("kind") == "table_row":
            return ("table", anchor["table"])
        if anchor.get("paragraph"):
            return ("paragraph", anchor["paragraph"])
        return ("chunk", chunk.id)

    boundary = key(hit)
    start, stop = index, index + 1
    while start > 0 and key(parts[start - 1]) == boundary:
        start -= 1
    while stop < len(parts) and key(parts[stop]) == boundary:
        stop += 1
    return boundary[0], parts[start:stop]
