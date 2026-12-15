"""Bounded, read-only contract analysis. Every tool inherits the same scope."""

import re
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from time import monotonic
from typing import TypedDict
from uuid import UUID

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from sqlalchemy import func, select

from ..contracts.access import require_contract, require_version
from ..contracts.amendments import amendments_for_comparison
from ..contracts.records import version_extraction, version_fields
from ..contracts.structured import category_of
from ..contracts.terms import read_reviews
from ..contracts.version_diff import VersionDiffError, compare_versions
from ..db.contracts import Contract, ContractVersion, select_version_chunks
from ..retrieval.context import chunk_source, parent_chunks
from ..retrieval.search import _quote_body, candidate_matches, is_nonoperative
from ..security.authorization import AuthorizationService
from .comparison import COMPARE_LIMIT, comparison_filters, execute_comparison
from .evidence import clause_excerpt
from .history import read_query_trace, save_query_trace
from .intent import infer_topics
from .query_plan import ComparisonPlan, QueryPlanError, parse_comparison
from .synthesis import QwenSynthesis, synthesize

_NAMES = {"payment": "付款", "breach": "违约责任", "renewal": "续约", "termination": "解除"}
_STATISTICS = re.compile(r"合计|总计|总金额|总额|统计|总共|一共|有多少份|累计|金额之和|金额汇总")
_CHANGES = re.compile(r"变更|变化|修改|改动|上一版|前一版|版本差异|版本对比|版本比较|新旧版本")
_SUPPLEMENT = re.compile("补充协议|补充合同|修订协议")
_KIND = re.compile(r"(采购|销售|服务|租赁|许可|保密)(?:合同|协议)")
_ASK_PARTY = re.compile(r"(?:与|跟|和)?([^，,。？！\n]{1,65}(?:公司|集团|事务所|银行))(?:的|签订的)(?:所有|全部)?(?:采购|销售|服务|租赁|许可|保密)?(?:合同|协议)")
_ROLE = re.compile(r"^(?:(?:帮我|请|查找|查询|统计|比较|列出|计算|找出|与|跟|和|再|其中|这些)+)")
_UNSUPPORTED = re.compile(r"诊断|天气|股票|风险评分|法律意见|判决|是否合法|诉讼策略")
_REVIEW_MODES = {"automatic": "自动续约", "nonautomatic": "不自动续约", "agreement": "另行协商"}


class Flow(TypedDict, total=False):
    need_supplement: bool
    need_versions: bool
    need_more: bool
    need_model: bool
    done: bool


def _scoped_payload(payload, database, identity):
    if not payload.previous_trace_id:
        return payload, None
    old = read_query_trace(payload.previous_trace_id, database, identity)
    if old["mode"] != "analysis" or not old["contracts"] or old["offset"] != 0 and not old.get("page_only"):
        raise HTTPException(409, "只能在上次分析返回的非空结果页中追问。")
    ids = [UUID(item["contract_id"]) for item in old["contracts"]]
    if payload.contract_ids and set(payload.contract_ids) != set(ids):
        raise HTTPException(422, "追问不可扩大原合同范围，请重新发起分析。")
    pinned = old.get("pinned")
    if payload.version_id and str(payload.version_id) != pinned:
        raise HTTPException(422, "追问不能切换历史版本，请另行发起。")
    active = payload.model_copy(update={"contract_ids": ids, "version_id": UUID(pinned) if pinned else None})
    if not pinned:
        live = database.execute(select(Contract.id, Contract.current_version_id).where(
            Contract.tenant_id == identity.tenant_id, Contract.id.in_(ids),
        )).all()
        if {(str(i), str(v) if v else None) for i, v in live} != {
            (e["contract_id"], e["version_id"]) for e in old["contracts"]
        }:
            raise HTTPException(409, "上次分析的合同版本已更新，请重新分析。")
    return active, old


def plan_query(payload, prior, *, defer_topics=False):
    question = payload.question
    if _UNSUPPORTED.search(question):
        raise HTTPException(422, "仅支持合同事实查询和对比。")
    version = bool(_CHANGES.search(question))
    linked = bool(_SUPPLEMENT.search(question))
    total = bool(_STATISTICS.search(question))
    category = _KIND.search(question)
    if category:
        kind = category_of(category[1])
        if payload.kind and payload.kind != kind:
            raise HTTPException(422, "问题与已选合同类型不一致。")
        payload = payload.model_copy(update={"kind": kind})
    planning_text = re.sub(r"^(?:其中的?|这些合同的?|上面这些合同的?|它们的?)", "", question) if prior else question
    if prior and re.search(r"和|以及|与|、", planning_text):
        planning_text = "分别查询" + planning_text
    try:
        plan = parse_comparison(planning_text, default_currency=payload.currency, defer_topics=defer_topics)
    except QueryPlanError as exc:
        if str(exc).startswith("请输入合同筛选条件") and (version or linked or total or category):
            plan = ComparisonPlan(topics=())
        else:
            raise HTTPException(422, str(exc)) from exc
    if found := _ASK_PARTY.search(question):
        party = _ROLE.sub("", found[1].strip())
        if party and not re.search(r"金额|付款|未来|比较|筛选|超过|[、与]", party) and (
                not plan.party or not re.search(r"(?:签订|签署|签了)", question)):
            plan = replace(plan, party=party)
    if not plan.topics and prior and not total and not linked and not version:
        plan = replace(plan, topics=tuple(prior["topics"]))
    if not plan.topics and linked:
        plan = replace(plan, topics=tuple(_NAMES))
    return payload, plan, version, linked, total


def totals(database, matching):
    """The complete filtered set, not just the visible evidence page. No FX assumptions."""
    source = matching.order_by(None).with_only_columns(
        ContractVersion.amount.label("value"), ContractVersion.currency.label("unit"), maintain_column_froms=True
    ).subquery()
    query = select(source.c.unit, func.count(), func.count(source.c.value), func.sum(source.c.value)).group_by(
        source.c.unit).order_by(source.c.unit)
    unknown, groups = 0, []
    for currency, count, known, total in database.execute(query):
        if not currency:
            unknown += count
            continue
        unknown += count - known
        if known:
            groups.append({"currency": currency, "count": known, "amount": format(Decimal(total), ".2f")})
    return {"groups": groups, "without_amount_or_currency": unknown}


def _topic_rows(row, topics):
    return row.get("topics", [row] if topics else [])


def _plan_fingerprint(payload):
    # Include the caller's filters and follow-up scope. A different page shares only topic labels.
    values = payload.model_dump_json(exclude={
        "qwen_consent", "qwen_plan_consent", "generate", "page_plan_id", "offset",
    })
    return sha256(values.encode()).hexdigest()


class Research:
    def __init__(self, payload, request, database, identity):
        self.payload = payload
        self.plan_key = None
        self.request = request
        self.db = database
        self.identity = identity
        self.start = monotonic()
        self.tools = {}
        self.events = []
        self.extra_libraries = set()
        self.evidence = []
        self.gaps = []
        self.changes = []
        self.links = []
        self.lines = []
        self.stats = None
        self.model_status = "off"
        self.claims = []
        self.comparisons = []
        self.terms = {}
        self.additional_reads = 0
        self.version_state = {}
        self.lookup_topics: set[str] = set()
        self.result = None

    @property
    def comparison(self) -> dict:
        """后续节点只读取已完成检索的结果。"""
        if self.result is None:
            raise RuntimeError("尚未完成合同检索。")
        return self.result

    def record(self, tool, **summary):
        self.events.append({"tool": tool, "elapsed_ms": round((monotonic() - self.start) * 1000), **summary})

    def plan(self, _):
        scoped, previous = _scoped_payload(self.payload, self.db, self.identity)
        engine = self.request.app.state.synthesis
        assisted = scoped.qwen_plan_consent and isinstance(engine, QwenSynthesis)
        reuse = scoped.page_plan_id
        if reuse and (scoped.generate or scoped.qwen_consent or scoped.qwen_plan_consent):
            raise HTTPException(422, "翻页不重复授权，请重新提交问题。")
        self.payload, self.query, changes, supplements, self.compute = plan_query(
            scoped, previous, defer_topics=bool(assisted or reuse))
        source = "rules"
        if reuse:
            stored = read_query_trace(reuse, self.db, self.identity)
            if (stored["mode"] != "analysis" or stored.get("plan_key") != _plan_fingerprint(scoped)
                    or not stored["topics"] or not set(stored["topics"]) <= set(_NAMES)):
                raise HTTPException(409, "翻页问题或条件已变化，请重新分析。")
            self.query = replace(self.query, topics=tuple(stored["topics"]))
            source = "previous_page"
        elif assisted and not self.query.terms.active():
            # Validate SQL filters before any request. Only the question can leave this node.
            effective, _, _ = comparison_filters(self.payload, self.query)
            if effective.expires_from and effective.expires_to and effective.expires_from > effective.expires_to:
                raise HTTPException(422, "到期日筛选起点应早于或等于终点。")
            decision = infer_topics(engine, scoped.question, min(8, 45 - (monotonic() - self.start)))
            if decision is None:
                # Never execute a partially parsed plan. Apply every original rule on fallback.
                self.payload, self.query, changes, supplements, self.compute = plan_query(scoped, previous)
                source = "rules_fallback"
            elif decision.clarify:
                raise HTTPException(422, "问题中的条款主题有歧义，请说明要查看哪些条款。")
            elif decision.topics:
                self.query = replace(self.query, topics=tuple(decision.topics))
                source = "qwen"
                self.plan_key = _plan_fingerprint(scoped)
            elif not (changes or supplements or self.compute or self.payload.kind or self.query.party
                      or self.query.minimum_amount is not None or self.query.maximum_amount is not None
                      or self.query.expires_from):
                raise HTTPException(422, "问题不属于支持的条款主题，请明确付款、违约、续约或解除。")
            else:
                # Preserve directory queries and explicit local tools, including their topic checks.
                self.payload, self.query, changes, supplements, self.compute = plan_query(scoped, previous)
                source = "rules_scope"
        self.record("plan", topics=list(self.query.topics), followup=bool(previous), source=source)
        return {"need_versions": changes, "need_supplement": supplements or bool(self.query.topics),
                "need_model": self.payload.generate and bool(self.query.topics)}

    def retrieve(self, _):
        self.result = execute_comparison(self.payload, self.request, self.db, self.identity,
                                             self.query, self.start, tools=self.tools)
        self.candidates = self.tools["candidates"]
        self.version_state = self.snapshot(self.candidates)
        self.review_state = read_reviews(self.db, [v.id for _, v in self.candidates if v])
        if self.compute:
            self.stats = totals(self.db, self.tools["matching"])
        self.record("sql", count=self.result["count"], totals=bool(self.stats))
        missing, hybrid = [], 0
        for index, ((record, version), row) in enumerate(zip(self.candidates, self.result["rows"], strict=True)):
            if not version:
                self.gaps.append({"contract_id": record.id, "reason": "尚无已发布版本"})
                continue
            for topic, item in zip(self.query.topics, _topic_rows(row, self.query.topics), strict=True):
                if item["status"] != "evidence":
                    missing.append((index, topic, item))
                hybrid += int(item.get("retrieval_mode") == "hybrid")
        self.missing = missing
        if self.query.topics:
            self.record("search", hybrid=hybrid, missing=len(missing))
        return {"need_more": bool(missing)}

    def supplement_search(self, _):
        # Revisit each missing topic once, first by structured fact, then by literal evidence.
        recovered = 0
        for index, topic, item in self.missing:
            record, version = self.candidates[index]
            extra = []
            if self.additional_reads < 20 and monotonic() - self.start < 22:
                self.additional_reads += 1
                terms = version_extraction(self.db, version)[1]["clauses"]
                extra = [c["source"] for c in terms if c["topic"] == topic][:3]
                chunks = list(self.db.scalars(select_version_chunks(version).limit(350)))
                if not extra:
                    for chunk in chunks:
                        if candidate_matches(topic, _quote_body(chunk.text)) and not is_nonoperative(chunk.text):
                            extra.append(chunk_source(chunk))
                            if len(extra) == 3:
                                break
            if extra:
                item.update(status="evidence", retrieval_mode="supplemental", evidence=extra,
                            summary=clause_excerpt(extra, topic=topic))
                original = self.tools["findings"][self.query.topics.index(topic)][index]
                original.update(item)
                recovered += 1
            else:
                self.gaps.append({"contract_id": record.id, "topic": topic, "reason": "未检出足够原文，需核对"})
        self.record("supplemental_search", attempts=self.additional_reads, recovered=recovered)
        return {"need_more": False}

    def cite(self, record, version, source, topic, role="clause"):
        identifier = len(self.evidence) + 1
        ref = {key: source[key] for key in ("chunk_id", "page", "source_anchor", "source_kind", "text") if key in source}
        self.evidence.append({"citation": identifier, "contract_id": record.id, "title": record.title,
                              "version_id": version.id, "version": version.number, "topic": topic,
                              "role": role, **ref})
        return identifier

    def read(self, _):
        parents = {}
        for (record, version), row in zip(self.candidates, self.comparison["rows"], strict=True):
            if not version or not self.query.topics:
                continue
            raw = list(self.db.scalars(select_version_chunks(version)))
            known = {p.id: p for p in raw}
            for topic, item in zip(self.query.topics, _topic_rows(row, self.query.topics), strict=True):
                for source in item["evidence"]:
                    hit = known.get(source["chunk_id"])
                    if not hit:
                        raise HTTPException(409, "引用范围已改变。")
                    # Split structured excerpts refer to distinct spans within a single stored chunk.
                    if not all(fragment in hit.text for fragment in source["text"].split("\n…\n")):
                        raise HTTPException(409, "引用与原件分块不一致。")
                    ref = self.cite(record, version, source, topic)
                    if source is item["evidence"][0] and len(parents) < 30:
                        kind, parts = parent_chunks(self.db, version, hit.id, parts=raw)
                        parents[ref] = {"kind": kind, "count": len(parts),
                                        "nearby": [chunk_source(p) for p in parts
                                                   if abs(p.ordinal-hit.ordinal) == 1][:2]}
            for decision in row.get("reviewed_terms", []):
                term = decision["clause"]
                if term["source"]["chunk_id"] not in known or term["source"]["text"] not in known[term["source"]["chunk_id"]].text:
                    raise HTTPException(409, "条款复核来源已改变。")
                decision["citation"] = self.cite(record, version, term["source"], term["topic"], "reviewed")
        self.parents = parents
        self.record("read_parent", pages_or_sections=len(parents))
        return {}

    def amendments(self, _):
        seen = set()
        self.lookup_topics = set(self.query.topics)
        if _SUPPLEMENT.search(self.payload.question):
            self.lookup_topics.add("other")
        for (record, version), row in zip(self.candidates, self.comparison["rows"], strict=True):
            if not version:
                continue
            links = [link for item in _topic_rows(row, self.query.topics) for link in item.get("amendments", [])]
            if _SUPPLEMENT.search(self.payload.question):
                links.extend(amendments_for_comparison(self.db, self.identity, [(record, version)], "other").get(record.id, []))
            for link in links:
                if link["id"] in seen:
                    continue
                seen.add(link["id"])
                sub = link["amendment"]
                other = require_contract(self.db, self.identity, sub["contract_id"])
                supplement = require_version(self.db, other, sub["version_id"])
                refs = [self.cite(record, version, link["base"], link["topic"], "base"),
                        self.cite(other, supplement, sub, link["topic"], "amendment")]
                self.extra_libraries.add(other.knowledge_base_id)
                self.links.append({"link_id": link["id"], "scope": link["scope_note"], "citations": refs})
        self.record("amendments", linked=len(seen))
        return {"need_supplement": False}

    def versions(self, _):
        for record, version in self.candidates:
            if not version:
                continue
            prior = self.db.scalar(select(ContractVersion).where(
                ContractVersion.tenant_id == record.tenant_id, ContractVersion.knowledge_base_id == record.knowledge_base_id,
                ContractVersion.contract_id == record.id, ContractVersion.state == "ready",
                ContractVersion.number < version.number,
            ).order_by(ContractVersion.number.desc()).limit(1))
            if not prior:
                self.gaps.append({"contract_id": record.id, "reason": "没有更早的已发布版本"})
                continue
            try:
                diff = compare_versions(self.db, prior, version)
            except VersionDiffError as exc:
                self.gaps.append({"contract_id": record.id, "reason": str(exc)})
                continue
            self.changes.append({"contract_id": record.id, "title": record.title, "from": prior.number,
                                 "to": version.number, "counts": diff["counts"],
                                 "old_version_id": prior.id, "new_version_id": version.id,
                                 "term_changes": diff.get("term_changes", [])})
        self.record("version_diff", compared=len(self.changes))
        return {"need_versions": False}

    def summarize(self, _):
        groups = defaultdict(list)
        for row in self.comparison["rows"]:
            for decision in row.get("reviewed_terms", []):
                term = decision["clause"]
                if term["topic"] == "payment" and term.get("period") is not None:
                    groups[(term["period_unit"], term.get("stage"))].append(
                        (term["period"], decision["citation"], row["contract_id"]))
                    self.terms[decision["citation"]] = {"contract": self.comparison["rows"].index(row) + 1,
                                                       "period": term["period"], "unit": term["period_unit"],
                                                       "stage": term.get("stage")}
                if term["topic"] == "renewal" and term.get("renewal_mode"):
                    self.claims.append({"text": row["title"] + " · " + _REVIEW_MODES[term["renewal_mode"]],
                                        "citations": [decision["citation"]]})
        units = {"day": "日", "calendar_day": "自然日", "business_day": "工作日",
                 "hour": "小时", "month": "个月", "year": "年"}
        for (unit, stage), values in groups.items():
            if len({v[2] for v in values}) < 2:
                continue
            low, high = min(values), max(values)
            stage_label = f"（{stage}）" if stage else ""
            self.claims.append({"text": f"已复核付款期限{stage_label}为 {low[0]} 至 {high[0]} {units[unit]}，"
                                        f"相差 {high[0] - low[0]} {units[unit]}。起算条件请分别核对。",
                                "citations": sorted({low[1], high[1]})})
        self.record("compare", statements=len(self.claims))
        return {}

    def generation(self, _):
        self.recheck()
        self.model_status, self.lines, self.comparisons = synthesize(
            self.request.app.state.synthesis, self.payload.question, self.evidence,
            min(25, 45 - (monotonic() - self.start)), terms=self.terms, qwen_consent=self.payload.qwen_consent)
        self.request.app.state.telemetry.synthesis.labels(self.model_status).inc()
        self.record("generate", outcome=self.model_status, accepted=len(self.lines),
                    provider=getattr(self.request.app.state.synthesis, "provider", None))
        return {"need_model": False}

    @staticmethod
    def snapshot(candidates):
        return [(c.id, c.title, c.number, c.kind, version.id if version else None, version_fields(version))
                for c, version in candidates]

    def recheck(self):
        allowed = AuthorizationService(self.db).list_readable_knowledge_base_ids(principal=self.identity)
        if not (self.tools["scope"] | self.extra_libraries) <= allowed:
            raise HTTPException(404, "分析期间授权范围已变化。")
        current = self.db.execute(self.tools["matching"].order_by(Contract.created_at.desc(), Contract.id)
                                  .offset(self.payload.offset).limit(COMPARE_LIMIT).execution_options(populate_existing=True)).all()
        if self.snapshot(current) != self.version_state:
            raise HTTPException(409, "分析期间合同版本已变化，请重新查询。")
        if read_reviews(self.db, [v.id for _, v in current if v]) != self.review_state:
            raise HTTPException(409, "条款复核结果已变化，请重新分析。")
        current_links = {link["id"] for topic in self.lookup_topics
                         for links in amendments_for_comparison(self.db, self.identity, current, topic).values()
                         for link in links}
        if current_links != {link["link_id"] for link in self.links}:
            raise HTTPException(409, "补充协议关联已变化，请重新分析。")
        count = self.db.scalar(select(func.count()).select_from(self.tools["matching"].order_by(None).subquery()))
        if count != self.comparison["count"]:
            raise HTTPException(409, "分析期间匹配数量发生变化。")
        if self.stats is not None and self.stats != totals(self.db, self.tools["matching"]):
            raise HTTPException(409, "分析期间统计范围发生变化。")

    def finish(self, _):
        self.recheck()
        self.record("validate", citations=len(self.evidence))
        elapsed = round((monotonic() - self.start) * 1000)
        extra = {"steps": self.events, "page_only": True,
                 "also_requires": [str(key) for key in self.extra_libraries],
                 "pinned": str(self.payload.version_id) if self.payload.version_id else None,
                 "previous": str(self.payload.previous_trace_id) if self.payload.previous_trace_id else None,
                 "sources": [{"version_id": str(item["version_id"]), "chunk_id": item["chunk_id"],
                              "role": item["role"], "citation": item["citation"]} for item in self.evidence]}
        if self.plan_key:
            extra["plan_key"] = self.plan_key
        trace = save_query_trace(self.db, self.identity, self.payload.question, self.query.topics, "analysis",
                                      self.candidates, self.tools["findings"], self.comparison["count"],
                                      self.payload.offset, elapsed, extra, scope=self.tools["scope"])
        self.comparison.update(trace_id=trace, analysis={
            "steps": self.events, "citations": self.evidence, "parents": self.parents, "summary": self.claims,
            "missing": self.gaps, "changes": self.changes, "amendments": self.links, "totals": self.stats,
            "model": self.model_status, "lines": self.lines, "comparisons": self.comparisons, "page_count": len(self.candidates),
            "coverage": [{"topic": name, "count": sum(item["status"] == "evidence" for item in group)}
                         for name, group in zip(self.query.topics, self.tools["findings"], strict=True)],
        })
        return {"done": True}

    def execute(self):
        graph = StateGraph(Flow)
        for name in ("plan", "retrieve", "supplement_search", "read", "amendments", "versions",
                     "summarize", "generation", "finish"):
            graph.add_node(name, getattr(self, name))
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "retrieve")
        graph.add_conditional_edges("retrieve", lambda s: "supplement_search" if s["need_more"] else "read")
        graph.add_edge("supplement_search", "read")
        graph.add_conditional_edges("read", lambda s: "amendments" if s["need_supplement"]
                                    else "versions" if s["need_versions"] else "summarize")
        graph.add_conditional_edges("amendments", lambda s: "versions" if s["need_versions"] else "summarize")
        graph.add_edge("versions", "summarize")
        graph.add_conditional_edges("summarize", lambda s: "generation" if s["need_model"] else "finish")
        graph.add_edge("generation", "finish")
        graph.add_edge("finish", END)
        with tracing_context(enabled=False):
            graph.compile().invoke({"done": False}, {"recursion_limit": 14})
        return self.result


def run_analysis(payload, request, database, identity):
    return Research(payload, request, database, identity).execute()
