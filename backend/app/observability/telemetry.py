"""Low-cardinality metrics and explicit, read-only local dependency checks."""
from __future__ import annotations

import os
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    start_http_server,
)
from pydantic import PrivateAttr
from sqlalchemy import select

from ..db.contracts import ContractTask
from ..retrieval.reranker import QwenReranker
from .model_usage import register_model_metrics

_SECONDS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60)


def start_worker_model_metrics():
    if os.environ.get("CONTRACT_WORKER_MODEL_METRICS") == "1":
        registry = CollectorRegistry()
        register_model_metrics(registry)
        start_http_server(9468, registry=registry)


class Telemetry:
    def __init__(self, registry):
        if os.environ.get("CONTRACT_ANALYSIS_PROVIDER") == "qwen":
            register_model_metrics(registry)
        self.latency = Histogram("contract_http_seconds", "Time until HTTP response headers",
                                 ("route", "method", "status"), registry=registry, buckets=_SECONDS)
        self.rerank = Histogram("contract_rerank_seconds", "Reranker latency, including any retry",
                                ("outcome",), registry=registry, buckets=_SECONDS)
        self.search = Counter("contract_retrieval", "Evidence retrieval at the contract/topic level",
                              ("topic", "mode", "outcome"), registry=registry)
        self.synthesis = Counter("contract_synthesis", "Bounded synthesis attempts", ("outcome",), registry=registry)
        self.qwen_requests = Counter("contract_qwen_requests", "Qwen requests attempted", registry=registry)
        self.qwen_reported = Counter("contract_qwen_reported", "Qwen responses reporting usage", registry=registry)
        self.qwen_tokens = Counter("contract_qwen_tokens", "Qwen total tokens reported", registry=registry)
        self.model_calls = Counter("contract_qwen_stage_requests", "Qwen attempts by operation",
                                   ("stage",), registry=registry)
        self.model_tokens = Counter("contract_qwen_stage_tokens", "Reported Qwen tokens by operation",
                                    ("stage",), registry=registry)
        self.dependencies = Gauge("contract_dependency_up", "Last internal dependency probe", ("service",), registry=registry)
        self._lock, self._next, self._latest = Lock(), 0.0, {}

    def checks(self, state):
        with self._lock:
            if monotonic() >= self._next:
                self._latest = probe(state)
                for name, good in self._latest.items():
                    self.dependencies.labels(name).set(int(good))
                self._next = monotonic() + 15
            return dict(self._latest)


class MeasuredReranker(QwenReranker):
    _telemetry = PrivateAttr(default=None)

    def measured_by(self, telemetry):
        self._telemetry = telemetry
        return self

    def rerank(self, *, query, documents, top_n):
        start, outcome = monotonic(), "error"
        try:
            result = super().rerank(query=query, documents=documents, top_n=top_n)
            outcome = "ok"
            return result
        finally:
            if self._telemetry:
                self._telemetry.rerank.labels(outcome).observe(monotonic() - start)


def probe(state):
    """Probe only known internal services. Do not generate text, embed user data, or start models."""
    result = {}

    def check(name, test):
        try:
            result[name] = bool(test())
        except Exception:  # noqa: BLE001 - 单项探针故障不能中止其余探针。
            result[name] = False

    def database():
        with state.database_session_factory() as session:
            session.scalar(select(ContractTask.id).limit(1))
        return True

    check("database", database)
    if state.contract_cache.client is not None:
        check("cache", state.contract_cache.client.ping)
    if state.originals is not None:
        check("originals", lambda: state.originals.check() is None)
    if not state.internal_probes:
        return result
    with httpx.Client(timeout=httpx.Timeout(2, connect=1), follow_redirects=False, trust_env=False) as http:
        if os.getenv("CONTRACT_MILVUS_URI") == "http://contract-milvus:19530":
            check("milvus", lambda: http.get("http://contract-milvus:9091/healthz").status_code == 200)
        if os.getenv("CONTRACT_RERANK_URL") == "http://contract-reranker:8080/rerank":
            check("reranker", lambda: http.get("http://contract-reranker:8080/health/ready").status_code == 200)
        jwks = state.settings.oidc_jwks_url
        if urlsplit(jwks).hostname in {"keycloak", "host.docker.internal", "localhost", "127.0.0.1"}:
            check("keycloak", lambda: http.get(jwks).status_code == 200)
        endpoints = {}

        def installed(origin, model):
            if origin not in endpoints:
                response = http.get(origin + "/api/tags")
                response.raise_for_status()
                endpoints[origin] = {item["name"] for item in response.json()["models"]}
            return model in endpoints[origin] or model + ":latest" in endpoints[origin]

        embedding = os.getenv("CONTRACT_EMBEDDING_BASE_URL", "").rstrip("/").removesuffix("/v1")
        if embedding in {"http://host.docker.internal:11434", "http://127.0.0.1:11434"}:
            check("embedding_model", lambda: installed(embedding, os.environ["CONTRACT_EMBEDDING_MODEL"]))
        if state.synthesis and state.synthesis.provider == "qwen":
            # Startup validates the secret and destination. No cloud requests from scrapers.
            result["qwen_configured"] = True
        elif state.synthesis:
            check("analysis_model", lambda: installed(state.synthesis.endpoint.removesuffix("/api/chat"),
                                                      state.synthesis.model))
    return result


def run_queue_exporter(broker_url, documents, index):
    """Passive broker queries from an internal-only service, no message consumption."""
    import pika
    from pika.exceptions import AMQPError

    from ..workers.broker import _connect

    registry = CollectorRegistry()
    up = Gauge("contract_broker_up", "Broker connection available", registry=registry)
    size = Gauge("contract_queue_ready", "Messages available for delivery", ("stage", "dead"), registry=registry)
    start_http_server(9467, registry=registry)
    queues = [(documents, "parse"), (index, "index")] if index else [(documents, "combined")]
    while True:
        try:
            with _connect(pika, broker_url) as connection:
                while True:
                    for queue, stage in queues:
                        for dead in (False, True):
                            name = queue + (".dead" if dead else "")
                            channel = connection.channel()
                            try:
                                stats = channel.queue_declare(queue=name, passive=True).method
                                size.labels(stage, str(dead).lower()).set(stats.message_count)
                            finally:
                                if channel.is_open:
                                    channel.close()
                    up.set(1)
                    connection.sleep(10)
        except (OSError, AMQPError):
            up.set(0)
            sleep(5)
