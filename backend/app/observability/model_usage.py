"""Usage accounting at physical-call boundaries; never collect prompt or credentials."""
import json
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from time import perf_counter
from uuid import uuid4

from prometheus_client import Counter, Histogram
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from ..db.model_usage_models import ModelUsageEvent, ModelUsageScope
from ..security.retrieval_scope import RetrievalScope

logger = logging.getLogger(__name__)
_current: ContextVar["UsageContext | None"] = ContextVar("model_usage_context", default=None)
STAGES = {"answer_generation", "conversation_rewrite", "query_embedding", "document_embedding", "rerank", "agent_decision",
          "query_planning", "answer_repair", "answer_regeneration", "context_selection"}
CALLS = Counter("enterprise_model_calls", "Physical model attempts", ["stage", "provider", "model", "status"])
TOKENS = Counter("enterprise_model_tokens", "Reported total tokens (not estimates)", ["stage", "provider", "model"])
UNKNOWN = Counter("enterprise_model_usage_unknown", "Calls without trustworthy total usage", ["stage", "provider", "model"])
COST = Counter("enterprise_model_estimated_cost", "Configured-price estimates, not supplier bills", ["provider", "model", "currency"])
LATENCY = Histogram("enterprise_model_call_seconds", "Physical model call latency", ["stage", "provider", "model"])
WRITE_FAILURES = Counter("enterprise_model_usage_write_failures", "Independent ledger write failures", ["operation"])


def register_model_metrics(registry):
    # API and Worker use independent, private registries. Avoid exposing the
    # default registry or any high-cardinality request/tenant labels.
    for metric in (CALLS, LATENCY, TOKENS, UNKNOWN, WRITE_FAILURES):
        registry.register(metric)


def parse_prices(raw):
    """Reject malformed configuration without logging its contents."""
    try:
        entries = json.loads(raw or "{}")
        if not isinstance(entries, dict):
            raise TypeError()
        prices = {}
        allowed = {"version", "currency", "input_per_million", "output_per_million", "cached_input_per_million", "total_per_million"}
        for key, value in entries.items():
            if not isinstance(value, dict) or set(value) - allowed or len(key) > 170 or ":" not in key:
                raise ValueError()
            if not re.fullmatch(r"[A-Z]{3}", value.get("currency", "")) or not re.fullmatch(r"[\w.-]{1,64}", value.get("version", "")):
                raise ValueError()
            price = dict(value)
            for name in allowed - {"version", "currency"}:
                if name in price:
                    rate = Decimal(str(price[name]))
                    if not rate.is_finite() or rate < 0 or rate > 1000000:
                        raise ValueError()
                    price[name] = str(rate)
            if "total_per_million" in price:
                if set(price) != {"version", "currency", "total_per_million"}:
                    raise ValueError()
            elif not {"input_per_million", "output_per_million"} <= set(price):
                raise ValueError()
            prices[key] = price
        return prices
    except (ValueError, TypeError, InvalidOperation):
        raise ValueError("MODEL_USAGE_PRICES_JSON 格式无效；请核对版本、币种和非负单价。") from None


def _count(value):
    return value if type(value) is int and 0 <= value <= 2147483647 else None


def normalize_usage(raw):
    raw = raw if isinstance(raw, dict) else {}
    inp = _count(raw.get("input_tokens", raw.get("prompt_tokens")))
    out = _count(raw.get("output_tokens", raw.get("completion_tokens")))
    total = _count(raw.get("total_tokens"))
    origin = "provider" if total is not None else "unknown"
    if total is None and inp is not None and out is not None:
        total, origin = _count(inp + out), "provider_components"
        if total is None:
            origin = "unknown"
    input_details = raw.get("input_token_details", raw.get("prompt_tokens_details")) or {}
    output_details = raw.get("output_token_details", raw.get("completion_tokens_details")) or {}
    cached = _count(input_details.get("cache_read", input_details.get("cached_tokens"))) if isinstance(input_details, dict) else None
    reasoning = _count(output_details.get("reasoning", output_details.get("reasoning_tokens"))) if isinstance(output_details, dict) else None
    # 用量计数不一致时，不将其作为计费依据。
    invalid = (inp is not None and out is not None and total is not None and inp + out != total
               or cached is not None and inp is not None and cached > inp
               or reasoning is not None and out is not None and reasoning > out
               or total is not None and any(n is not None and n > total for n in (inp, out)))
    if invalid:
        inp = out = total = cached = reasoning = None
        origin = "unknown"
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": total,
                "cached_input_tokens": cached, "reasoning_tokens": reasoning, "usage_source": origin}


def estimate_cost(usage, price):
    if not price or usage["total_tokens"] is None:
        return None
    if "total_per_million" in price:
        return Decimal(usage["total_tokens"]) * Decimal(price["total_per_million"]) / 1000000
    inp, out = usage["input_tokens"], usage["output_tokens"]
    if inp is None or out is None:
        return None
    cached = usage["cached_input_tokens"] or 0
    # 缺少缓存明细时按标准输入单价估算。
    if cached and "cached_input_per_million" not in price:
        return None
    return (Decimal(inp - cached) * Decimal(price["input_per_million"])
            + Decimal(cached) * Decimal(price.get("cached_input_per_million", "0"))
            + Decimal(out) * Decimal(price["output_per_million"])) / 1000000


# 把模型调用登记为待结算账目，再根据调用结果结算用量和状态。
class UsageSink:
    def __init__(self, factory):
        self.factory = factory

    def begin(self, row, knowledge_base_ids):
        with self.factory() as session:
            session.add(ModelUsageEvent(**row))
            session.flush()
            session.add_all(ModelUsageScope(event_id=row["id"], tenant_id=row["tenant_id"], knowledge_base_id=kb)
                            for kb in knowledge_base_ids)
            session.commit()

    def finish(self, event_id, tenant_id, values):
        with self.factory() as session:
            # 已结算的事件保留原结果，只有待结算事件可以写入最终用量。
            result = session.execute(update(ModelUsageEvent).where(
                ModelUsageEvent.id == event_id, ModelUsageEvent.tenant_id == tenant_id,
                ModelUsageEvent.status == "pending",
            ).values(**values))
            session.commit()
            return result.rowcount == 1


@dataclass
class UsageContext:
    scope: RetrievalScope
    request_id: str
    actor_user_id: object = None
    sink: UsageSink | None = None
    prices: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    actor_external_subject: str | None = None


# 把请求或任务的身份、可访问范围和归属标识交给下游模型调用，便于检索和生成共用同一份用量上下文。
@contextmanager
def usage_context(*, scope, session=None, settings=None, request_id=None, actor_user_id=None,
                  actor_external_subject=None, **links):
    from .trace import start_model_usage
    start_model_usage()
    parent = _current.get()
    if parent is not None:
        if scope.tenant_id != parent.scope.tenant_id or not scope.knowledge_base_ids <= parent.scope.knowledge_base_ids:
            raise ValueError("模型审计上下文不能扩大授权范围。")
        yield parent
        return
    sink = None
    if session is not None and hasattr(session, "get_bind"):
        # 通过数据库引擎另开会话提交用量，避免业务事务回滚时丢失记录。
        bind = session.get_bind()
        from sqlalchemy.engine import Engine
        # SQLite 内存测试可能共用同一个连接，此时单独提交用量
        # 会误提交业务事务。生产环境使用 PostgreSQL。
        if isinstance(bind, Engine) and bind.dialect.name == "postgresql":
            sink = UsageSink(sessionmaker(bind=bind, expire_on_commit=False))
    context = UsageContext(scope, request_id or uuid4().hex, actor_user_id, sink,
                           getattr(settings, "model_usage_prices", {}),
                           {k: str(v) for k, v in links.items() if k in {"conversation_id", "job_id", "document_id"} and v is not None})
    context.actor_external_subject = actor_external_subject
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def audited_scope(function):
    """Bind direct service/CLI/evaluation entry points as well as HTTP calls."""
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        principal = kwargs.get("principal")
        with usage_context(scope=kwargs["scope"], session=kwargs.get("session", getattr(self, "_session", None)),
                           settings=getattr(self, "_settings", None),
                           actor_user_id=getattr(principal, "user_id", kwargs.get("created_by_user_id")),
                           actor_external_subject=getattr(principal, "external_subject", None),
                           conversation_id=kwargs.get("conversation_id"), document_id=kwargs.get("document_id")):
            return function(self, *args, **kwargs)
    return wrapped


def current_usage_context():
    """Trusted request-local actor and accounting, never exposed as a model tool."""
    return _current.get()


def _failure_details(error):
    """Keep exception types and transport metadata, never messages or bodies."""
    chain, seen = [], set()
    status = request_id = transport_errno = None
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append(type(error).__name__)
        response = getattr(error, "response", None)
        code = getattr(error, "status_code", None)
        if code is None and response is not None:
            code = response.status_code
        if status is None and type(code) is int and 100 <= code <= 599:
            status = code
        candidate = getattr(error, "request_id", None)
        if candidate is None and response is not None:
            candidate = response.headers.get("x-request-id") or response.headers.get("request-id")
        if request_id is None and isinstance(candidate, str) and re.fullmatch(r"[\w.-]{1,128}", candidate):
            request_id = candidate
        if isinstance(error, OSError) and type(error.errno) is int:
            transport_errno = error.errno
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return {"error_chain": chain, "http_status_code": status, "transport_errno": transport_errno,
                "provider_request_id": request_id}


# 每次调用尝试对应一个事件，同一阶段的重试单独计账。
class ModelCall:
    def __init__(self, stage, model, provider="dashscope"):
        if stage not in STAGES:
            raise ValueError("Unknown model usage stage")
        self.stage, self.model, self.provider = stage, model, provider
        self.id, self.usage, self.provider_request_id = uuid4(), normalize_usage(None), None
        self.context = _current.get()
        self.persisted = False
        self.finished = False

    def _write(self, operation, *args):
        try:
            if self.context is None or self.context.sink is None:
                raise RuntimeError("Missing usage sink")
            written = getattr(self.context.sink, operation)(*args)
            if written is False:
                raise RuntimeError("No pending ledger event was finalized")
            return True
        except Exception as exc:  # noqa: BLE001 - 审计写入失败单独计数，不记录原始异常文本。
            WRITE_FAILURES.labels(operation).inc()
            logger.error("model_usage.write_failed operation=%s error_type=%s event_id=%s", operation, type(exc).__name__, self.id)
            return False

    def __enter__(self):
        from .eval_budget import current_budget
        budget = current_budget()
        if budget is not None:
            budget.before_call()
        self.started = perf_counter()
        context = self.context
        if context is not None and context.sink is not None:
            self.persisted = self._write("begin", {
                "id": self.id, "tenant_id": context.scope.tenant_id, "request_id": context.request_id,
                "actor_user_id": context.actor_user_id, "stage": self.stage, "provider": self.provider, "model": self.model,
                "created_at": datetime.now(UTC), "status": "pending",
                "details": dict(context.links, usage_source="unknown")}, context.scope.knowledge_base_ids)
        return self

    def observe(self, raw, provider_request_id=None):
        self.usage = normalize_usage(raw)
        # 只保留供应商请求 ID，过滤异常正文、其他响应元数据和 LangChain 运行 ID。
        if isinstance(provider_request_id, str) and re.fullmatch(r"[\w.-]{1,128}", provider_request_id):
            self.provider_request_id = provider_request_id

    def __exit__(self, exc_type, exc, tb):
        if self.finished:
            return False
        self.finished = True
        duration = perf_counter() - self.started
        status = "error" if exc_type else "success"
        failure = _failure_details(exc) if exc is not None else {}
        error_request_id = failure.pop("provider_request_id", None)
        self.provider_request_id = self.provider_request_id or error_request_id
        price = self.context.prices.get(f"{self.provider}:{self.model}") if self.context else None
        cost = estimate_cost(self.usage, price)
        details = dict(self.context.links if self.context else {},
                       usage_source=self.usage["usage_source"], cached_input_tokens=self.usage["cached_input_tokens"],
                       reasoning_tokens=self.usage["reasoning_tokens"], duration_ms=round(duration * 1000, 3),
                       error_type=exc_type.__name__ if exc_type else None,
                       provider_request_id=self.provider_request_id, price_snapshot=price, **failure)
        values = dict(status=status, **{key: self.usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")},
                      estimated_cost=cost, currency=price["currency"] if price else None, details=details)
        stored = self._write("finish", self.id, self.context.scope.tenant_id, values) if self.persisted and self.context is not None else False
        row = dict(event_id=str(self.id), request_id=self.context.request_id if self.context else None,
                   stage=self.stage, provider=self.provider, model=self.model,
                   **{**values, "estimated_cost": str(cost) if cost is not None else None}, persisted=stored)
        if self.context is not None:
            self.context.events.append(row)
        from .eval_budget import current_budget
        budget = current_budget()
        if budget is not None:
            budget.after_call(self.usage["total_tokens"])
        from .trace import record_model_usage
        record_model_usage(row)
        labels = (self.stage, self.provider, self.model)
        CALLS.labels(*labels, status).inc()
        LATENCY.labels(*labels).observe(duration)
        if self.usage["total_tokens"] is None:
            UNKNOWN.labels(*labels).inc()
        else:
            TOKENS.labels(*labels).inc(self.usage["total_tokens"])
        if cost is not None and price is not None:
            COST.labels(self.provider, self.model, price["currency"]).inc(float(cost))
        return False


def invoke_structured(model, messages, *, stage, model_name):
    with ModelCall(stage, model_name) as call:
        result = model.invoke(messages)
        if isinstance(result, dict) and "raw" in result:
            raw = result["raw"]
            usage = getattr(raw, "usage_metadata", None)
            metadata = getattr(raw, "response_metadata", {}) or {}
            call.observe(usage or metadata.get("token_usage"), metadata.get("request_id"))
            if result.get("parsing_error") is not None:
                raise result["parsing_error"]
            return result["parsed"]
        # 注入的模型可能不提供原始用量，此时明确标记为未知。
        return result


def summarize_usage(events, *, observed=True):
    events = list({row["event_id"]: row for row in events}.values())
    known = [row for row in events if row.get("total_tokens") is not None]
    costs = {}
    for row in events:
        if row.get("estimated_cost") is not None:
            currency = row["currency"]
            costs[currency] = costs.get(currency, Decimal(0)) + Decimal(str(row["estimated_cost"]))
    return {"observed": observed, "calls": len(events) if observed else None,
                "reported_total_tokens": sum(row["total_tokens"] for row in known) if observed else None,
                "unknown_usage_calls": len(events) - len(known) if observed else None,
                "unknown_usage_rate": (len(events) - len(known)) / len(events) if events else None,
                "unpriced_calls": sum(row.get("estimated_cost") is None for row in events) if observed else None,
                "unpersisted_calls": sum(not row.get("persisted", False) for row in events) if observed else None,
                "estimated_cost_by_currency": {key: str(value) for key, value in costs.items()},
                "errors": sum(row.get("status") == "error" for row in events) if observed else None}
