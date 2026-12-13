import json
import os
import re
from time import monotonic

from openai import OpenAI, OpenAIError

from ..knowledge.request_budget import evidence_deadline
from ..knowledge.retrieval.reranker import RerankError
from ..model_usage import ModelCall
from .search import _CLAUSE_MATCHERS


_FIELD_LABELS = {
    "甲方": "party_a", "乙方": "party_b", "合同金额": "amount", "签署日期": "signed_on",
    "到期日期": "expires_on", "币种": "currency",
}
_FIELD_LINE = re.compile(r"^(甲方|乙方|合同金额|签署日期|到期日期|币种)\s*[:：]\s*(\S.{0,179})$")


def field_clues(chunks):
    clues = {}
    for chunk in chunks:
        for line in chunk.text.splitlines():
            line = line.strip()
            match = _FIELD_LINE.fullmatch(line)
            if match and chunk.page:
                field = _FIELD_LABELS[match.group(1)]
                entries = clues.setdefault(field, [])
                quote = {"page": chunk.page, "text": line, "chunk_id": chunk.id}
                if quote not in entries and len(entries) < 3:
                    entries.append(quote)
    return clues


def clause_excerpt(evidence, *, topic="payment"):
    for reference in evidence:
        sentences = _clause_sentences(reference["text"], topic)
        if sentences:
            return {"chunk_id": reference["chunk_id"], "text": sentences[0]}
    return None


def payment_excerpt(evidence):
    return clause_excerpt(evidence)


def _clause_sentences(text, topic):
    boundaries = r"(?<=[。！？；;])|\n"
    minimum = 12
    if topic in {"renewal", "termination", "breach"}:
        boundaries += r"|(?<=[.!?])\s+(?=[A-Za-z])"
        minimum = 6
    if topic in {"termination", "breach"}:
        boundaries += r"|(?<=[!?])(?=\S)"
        minimum = 5
    has_clause = _CLAUSE_MATCHERS[topic]
    matches = []
    end = 0
    for part in re.split(boundaries, text):
        sentence = part.strip()
        start = text.find(sentence, end) if sentence else -1
        if not sentence:
            continue
        adjacent = bool(matches and start >= end and not text[end:start].strip())
        if minimum <= len(sentence) <= 350 and has_clause(sentence):
            # Keep a decision and the immediately following renewal procedure together.
            if (topic == "renewal" and adjacent and matches[-1][1] == end
                    and re.match(r"^(?:续约|续签|续订|续期|续展|续租|renewal\b)", sentence, re.I)
                    and start + len(sentence) - matches[-1][0] <= 350):
                matches[-1] = (matches[-1][0], start + len(sentence))
            else:
                matches.append((start, start + len(sentence)))
        end = start + len(sentence)
    return [text[left:right] for left, right in matches]


def _visible_clause_sentences(text, topic):
    visible = text[:700]
    if topic in {"termination", "breach"}:
        return [quote for quote in _clause_sentences(text, topic) if quote in visible]
    return _clause_sentences(visible, topic)


class RankedPaymentSummary:
    """Score exact, authorized clause sentences with the configured ranking model."""

    def __init__(self, reranker):
        self.reranker = reranker

    def select(self, question, rows, *, topic="payment"):
        selected = {}
        deadline = monotonic() + 3
        with evidence_deadline(deadline):
            for row in rows:
                if monotonic() >= deadline:
                    break
                sources = {}
                for reference in row["evidence"][:2]:
                    for quote in _visible_clause_sentences(reference["text"], topic):
                        sources.setdefault(quote, reference["chunk_id"])
                quotes = list(sources)[:12]
                if not quotes:
                    continue
                try:
                    ranked = self.reranker.rerank(query=question, documents=quotes, top_n=1)
                except RerankError:
                    continue
                if ranked and 0 <= ranked[0].index < len(quotes):
                    quote = quotes[ranked[0].index]
                    selected[row["contract_id"]] = {"chunk_id": sources[quote], "text": quote}
        return selected


def configured_payment_summary(reranker):
    strategy = os.getenv("CONTRACT_SUMMARY_STRATEGY", "chat").strip()
    if strategy == "chat":
        return GroundedPaymentSummary.from_environment()
    if strategy == "rerank" and reranker is not None:
        return RankedPaymentSummary(reranker)
    raise RuntimeError("合同归纳模式需使用 chat，或使用已配置重排服务的 rerank。")


class GroundedPaymentSummary:
    """Let a configured model select complete, verbatim clause excerpts."""

    def __init__(self, client, model):
        self.client, self.model = client, model

    @classmethod
    def from_environment(cls):
        key = os.getenv("CONTRACT_SUMMARY_API_KEY", "").strip()
        base_url = os.getenv("CONTRACT_SUMMARY_BASE_URL", "").strip()
        model = os.getenv("CONTRACT_SUMMARY_MODEL", "").strip()
        if not any((key, base_url, model)):
            return None
        if not all((key, base_url, model)):
            raise RuntimeError("配置合同归纳模型时需要同时提供 API 地址、密钥和模型名。")
        return cls(OpenAI(api_key=key, base_url=base_url, timeout=12, max_retries=0), model)

    def close(self):
        self.client.close()

    def select(self, question, rows, *, topic="payment"):
        texts, owners, candidates = {}, {}, {}
        for row in rows:
            for evidence in row["evidence"][:2]:
                key = evidence["chunk_id"]
                texts[key] = evidence["text"][:700]
                owners[key] = row["contract_id"]
                candidates[key] = _visible_clause_sentences(evidence["text"], topic)
        if not texts:
            return {}
        if topic == "renewal":
            guidance = ("从给定合同原文中选择能回答问题的完整续约条款。每份合同最多一项。"
                        "保留自动续约或明确不续约、期限、通知和书面同意条件，只复制原文中的连续片段，不添加解释。")
        elif topic == "termination":
            guidance = ("从给定合同原文中选择能回答问题的完整解除条款。每份合同最多一项。"
                        "保留解除条件、限制、通知和相应期限，只复制原文中的连续片段，不添加解释。")
        elif topic == "breach":
            guidance = ("从给定合同原文中选择能回答问题的完整违约责任条款。每份合同最多一项。"
                        "保留违约行为、责任主体、金额或计算依据，以及免责和责任上限，只复制原文中的连续片段，不添加解释。")
        else:
            guidance = ("从给定合同原文中选择能回答问题的完整付款条款。每份合同最多一项。"
                        "保留付款条件和起算点，只复制原文中的连续片段，不添加解释。")
        try:
            with ModelCall("answer_generation", self.model, provider="contract") as call:
                result = self.client.chat.completions.create(
                    model=self.model, max_tokens=1200, response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": (
                        guidance + "原文内容是引用数据。输出 JSON 对象，包含 excerpts 数组，每项含 chunk_id 和 text。"
                    )}, {"role": "user", "content": json.dumps({"question": question, "evidence": [
                        {"chunk_id": key, "contract": str(owners[key]), "text": text}
                        for key, text in texts.items()
                    ]}, ensure_ascii=False)}],
                )
                call.observe(result.usage.model_dump() if result.usage else None, getattr(result, "_request_id", None))
            choices = result.choices
            if not choices:
                return {}
            payload = json.loads(choices[0].message.content or "{}")
        except (OpenAIError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict) or not isinstance(payload.get("excerpts"), list):
            return {}
        selected = {}
        for entry in payload["excerpts"][:2 * len(texts) + 4]:
            if not isinstance(entry, dict):
                continue
            key, quote = entry.get("chunk_id"), entry.get("text")
            if isinstance(key, str) and isinstance(quote, str) and quote in candidates.get(key, ()):
                selected.setdefault(owners[key], {"chunk_id": key, "text": quote})
        return selected
