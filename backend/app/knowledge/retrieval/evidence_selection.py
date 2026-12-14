"""Applicability selection over already-authorized candidates, never grants access."""
import re

from langchain_core.documents import Document

from ...documents.policy_metadata import extract_policy, parse_date, policy_label
from ..temporal import query_period
from .evidence_expansion import (
    asks_incident_cause,
    incident_cause_quote,
    incident_identifiers,
    incident_source_matches,
)
from .evidence_quality import evidence_role, prefer_content


def select_evidence(question, documents):
    """Remove only explicitly inapplicable policies; preserve unknown/conflicts.

    Supersession requires explicit ``supersedes`` document codes plus matching
    ``rule_scope`` administrator metadata; neither date nor filename implies it.
    """
    period = query_period(question)
    selected = []
    by_source = {}
    for doc in documents:
        key = str(doc.metadata.get("document_id") or doc.metadata.get("source_id") or doc.metadata.get("source") or doc.metadata.get("document_name", ""))
        by_source.setdefault(key, []).append(doc)
    for group in by_source.values():
        inferred = extract_policy("\n".join(doc.page_content for doc in group), str(group[0].metadata.get("document_name", "")))
        for doc in group:
            stored = doc.metadata.get("policy")
            policy = {**inferred, **(stored if isinstance(stored, dict) else {})}
            start, end = parse_date(policy.get("effective_from")), parse_date(policy.get("effective_to"))
            if period and ((start and start > period[1]) or (end and end < period[0])):
                continue
            # 只有明确知道替代规则适用于查询时段，才排除被替代的旧规则。
            reason = "explicit_period_match" if period and (start or end) else "unknown_or_no_time_filter"
            selected.append(Document(page_content=doc.page_content, id=getattr(doc, "id", None),
                                     metadata={**doc.metadata, "policy": policy, "policy_selection": reason,
                                               "evidence_role": evidence_role(doc)}))
    replacements = {}
    if period:
        for doc in selected:
            p = doc.metadata["policy"]
            start, end = parse_date(p.get("effective_from")), parse_date(p.get("effective_to"))
            if p.get("rule_scope") and p.get("document_code") and start and start <= period[0] and (end is None or end >= period[1]):
                for code in p.get("supersedes", []) if isinstance(p.get("supersedes"), list) else []:
                    if code != p["document_code"]:
                        replacements[(str(code), str(p["rule_scope"]))] = p.get("document_code")
    # 沿明确的替代关系追溯，发现循环时保留相关证据。
    def acyclic(key):
        visited = set()
        while key in replacements:
            if key in visited:
                return False
            visited.add(key)
            key = (str(replacements[key]), key[1])
        return True
    replacements = {key: value for key, value in replacements.items() if acyclic(key)}
    selected = [doc for doc in selected if (str(doc.metadata["policy"].get("document_code")),
                str(doc.metadata["policy"].get("rule_scope"))) not in replacements]
    incident_matches = incident_source_matches(question, selected)
    for doc in selected:
        key = str(doc.metadata.get('document_id') or doc.metadata.get('source_id')
                  or doc.metadata.get('source') or '')
        # 在本次请求中重新计算事件来源匹配结果。
        doc.metadata['matched_incident_ids'] = sorted(incident_matches.get(key, set()))
    # 截取排名前 k 项之前优先保留正文证据。
    # 避免主题优先级使专题封面排在其他文档的可用正文之前。
    def identity(doc):
        return (str(doc.metadata.get("document_id") or doc.metadata.get("source", "")),
                getattr(doc, "id", None) or doc.metadata.get("chunk_id") or doc.page_content)
    indices = {identity(doc): i for i, doc in enumerate(documents)}
    # 查询具体事件时，即便用户询问 Webhook 是否为原因，
    # 也要保留事件范围，避免退化为通用政策查询。
    webhook_only = (bool(re.search("Webhook", question, re.IGNORECASE))
                    and not re.search(r"API|开放平台", question, re.IGNORECASE)
                    and not incident_identifiers(question))
    content_first = prefer_content(question)
    def priority(doc):
        p = doc.metadata["policy"]
        specific = webhook_only and "webhook" in p.get("topics", [])
        front_matter = content_first and doc.metadata["evidence_role"] == "front_matter"
        incident_cause = (asks_incident_cause(question) and doc.metadata['matched_incident_ids']
                          and incident_cause_quote(doc.page_content, str(doc.metadata.get('section_path', ''))))
        return (front_matter, not bool(incident_cause), not specific,
                indices.get(identity(doc), len(documents)))
    selected.sort(key=priority)
    return selected


def render_for_rerank(doc):
    label = policy_label(doc.metadata.get("policy", {}))
    return (label + "\n" if label else "") + doc.page_content
