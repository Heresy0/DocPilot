"""Question-aware reservations inside the existing per-source context budget.

This is a bounded ordering heuristic over supplied evidence, not a relevance,
authority or truth classifier. It never fetches documents or invents facts.
"""
import re
import unicodedata

from ..retrieval.evidence_quality import prefer_content

_EVENTS = ("验收", "上线", "发布", "交付", "修复", "恢复", "关闭", "付款")
_FINAL_QUERY = re.compile(r"最后|最终|实际|是否(?:已经|已)|何时|什么时候|哪天|日期|时间")
_CAUSE_QUERY = re.compile(r"为何|为什么|原因|根因|因何")
_DATE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}月\d{1,2}日")
_PLANNED = re.compile(r"计划|原定|拟于|预计|安排|目标|调整至")
_RANGE = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*[~至—–-]\s*([+-]?\d+(?:\.\d+)?)\s*\)?\s*([A-Za-zμ%°]+)")


def _range_facets(text):
    normalized = unicodedata.normalize('NFKC', text)
    return list(dict.fromkeys('range:' + '|'.join(match.groups()) for match in _RANGE.finditer(normalized)))


def source_key(document):
    metadata = document.metadata
    return str(metadata.get("source_id") or metadata.get("document_id")
               or metadata.get("source") or "未知来源")


def _body(document):
    # 判断是否含有实际规定时，先排除切分器添加的文档、章节和页码标记。
    return "\n".join(line for line in document.page_content.splitlines()
                     if not re.match(r"^(?:文档|章节|页码)[:：]", line.strip()))


def _facets(question):
    facets = []
    if _FINAL_QUERY.search(question):
        facets.extend("event:" + event for event in _EVENTS if event in question)
    if _CAUSE_QUERY.search(question):
        facets.append("cause")
    ranges = _range_facets(question)
    if len(ranges) > 1:
        facets.extend(ranges)
    return facets


def _support(document, facet):
    body = _body(document)
    if facet.startswith('range:'):
        # 从来源匹配明确写出的区间和单位。
        # 禁止推断单位等价关系或把问题里的区间当作证据。
        if facet in _range_facets(str(document.metadata.get('section_path', ''))):
            return 2
        return int(facet in _range_facets(body))
    if facet == "cause":
        return int(bool(re.search(r"根因|因为|由于|导致|原因(?:是|为)|要求新增", body)))
    # 判断项目是否验收时，排除仅完成验收账号或环境准备的表述。
    event = re.escape(facet.split(":", 1)[1]) + r"(?!账号|账户|环境|材料|准备|条件|脚本|记录|申请)"
    statements = re.split(r"[。；;,，\n]", body)
    scores = []
    for statement in statements:
        if not re.search(event, statement):
            continue
        # 明确写出的未完成状态也可以回答实际进展问题。
        actual = bool(re.search(
            rf"(?:签署|完成|通过|已于|已经|尚未|未能|未完成).{{0,30}}{event}"
            rf"|{event}.{{0,20}}(?:完成|通过|结束|尚未|未完成)", statement,
        ))
        if actual and not _PLANNED.search(statement):
            scores.append(2 + int(bool(_DATE.search(statement))))
    return max(scores, default=0)


def select_context_chunks(documents, *, question, max_per_source):
    """Reserve a directly supportive witness, then fill by original ranking.

    A source's top hit is retained when the budget permits. Ordinary and explicit
    metadata questions retain the original order. Negative facts are not removed.
    """
    facets = _facets(question) if prefer_content(question) else []
    groups = {}
    for index, document in enumerate(documents):
        groups.setdefault(source_key(document), []).append(index)
    selected, reservations = set(), []
    for indices in groups.values():
        witnesses = []
        # 仅当来源限额会淘汰候选时，才为直接支持问题的证据预留位置。
        if len(indices) > max_per_source:
            for facet in facets:
                witness = max(indices, key=lambda index: (_support(documents[index], facet), -index))
                if _support(documents[witness], facet) and witness not in witnesses:
                    witnesses.append(witness)
                    reservations.append({"chunk_id": str(getattr(documents[witness], "id", None)
                                                         or documents[witness].metadata.get("chunk_id") or ""),
                                             "facet": facet})
        required = ([indices[0]] if max_per_source > 1 else []) + witnesses
        chosen = list(dict.fromkeys(required + indices))[:max_per_source]
        selected.update(chosen)
    # 按全局重排的原顺序返回选中分块，保持引用稳定。
    return [doc for index, doc in enumerate(documents) if index in selected], reservations
