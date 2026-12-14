from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers

from ..api.frontend import _issuer_origin, browser_settings
from ..db.session import create_database_engine, create_session_factory
from ..governance.redis_client import create_redis_client
from ..governance.tenant_rate_limiter import TenantRateLimiter
from ..security.oidc import OidcTokenVerifier
from .administration import router as administration
from .api import router
from .cache import ContractCache
from .config import ContractSettings, rerank_options
from .evidence import configured_payment_summary
from .models import ContractOutbox, ContractStageRun, ContractTask, utcnow
from .objects import Originals
from .synthesis import configured_synthesis
from .telemetry import MeasuredReranker, Telemetry
from .vectors import ContractVectors

STATIC = Path(__file__).parent / "static"
AUTH_SCRIPT = Path(__file__).parents[1] / "static" / "auth.js"


class UploadLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope["method"] != "POST"
                or not path.startswith("/api/contracts/") or not path.endswith("/versions")):
            await self.app(scope, receive, send)
            return
        ceiling = scope["app"].state.settings.max_upload_bytes + 64 * 1024
        length = Headers(scope=scope).get("content-length", "")
        if length.isdecimal() and int(length) > ceiling:
            await JSONResponse({"detail": "上传请求超过大小限制。"}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def bounded_receive():
            nonlocal received
            event = await receive()
            received += len(event.get("body", b""))
            if received > ceiling:
                raise HTTPException(413, "上传请求超过大小限制。")
            return event

        await self.app(scope, bounded_receive, send)


class TaskMetrics:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def collect(self):
        jobs = GaugeMetricFamily("contract_tasks", "Persisted contract processing tasks", labels=["status"])
        pending = GaugeMetricFamily("contract_outbox_due", "Contract events awaiting publication")
        expired = GaugeMetricFamily("contract_expired_leases", "Running jobs awaiting automatic recovery")
        oldest = GaugeMetricFamily("contract_oldest_wait_seconds", "Age of the oldest due task")
        failure = GaugeMetricFamily("contract_failed_attempts", "Persisted failed stage attempts", labels=["stage"])
        elapsed = GaugeMetricFamily("contract_stage_mean_seconds", "Mean duration of completed stage attempts", labels=["stage"])
        with self.session_factory() as session:
            for status, count in session.execute(select(ContractTask.status, func.count()).group_by(ContractTask.status)):
                jobs.add_metric([status], count)
            pending.add_metric([], session.scalar(select(func.count()).select_from(ContractOutbox).where(
                ContractOutbox.published_at.is_(None), ContractOutbox.available_at <= utcnow(),
            )))
            now = utcnow()
            expired.add_metric([], session.scalar(select(func.count()).select_from(ContractTask).where(
                ContractTask.status == "running", ContractTask.lease_until <= now)))
            due = session.scalar(select(func.min(ContractTask.available_at)).where(
                ContractTask.status == "queued", ContractTask.available_at <= now))
            oldest.add_metric([], max(0, (now - due.replace(tzinfo=now.tzinfo)).total_seconds()) if due else 0)
            for stage, count in session.execute(select(ContractStageRun.stage, func.count()).where(
                    ContractStageRun.status == "failed").group_by(ContractStageRun.stage)):
                failure.add_metric([stage], count)
            bind = session.get_bind()
            if bind.dialect.name == "postgresql":
                seconds = func.extract("epoch", ContractStageRun.finished_at - ContractStageRun.started_at)
                for stage, mean in session.execute(select(ContractStageRun.stage, func.avg(seconds)).where(
                    ContractStageRun.finished_at.is_not(None),
                ).group_by(ContractStageRun.stage)):
                    elapsed.add_metric([stage], float(mean))
        yield jobs
        yield pending
        yield elapsed
        yield expired
        yield oldest
        yield failure


def create_app(settings=None, *, session_factory=None, token_verifier=None, vectors=None,
               payment_summary=None, reranker=None):
    @asynccontextmanager
    async def lifespan(app):
        config = settings or ContractSettings.from_environment()
        engine = None if session_factory is not None else create_database_engine(config.database_url)
        factory = create_session_factory(engine) if engine is not None else session_factory
        redis = create_redis_client(config.redis_url, connect_timeout_seconds=1, socket_timeout_seconds=1) if config.redis_url else None
        registry = CollectorRegistry()
        registry.register(TaskMetrics(factory))
        app.state.telemetry = Telemetry(registry)
        app.state.internal_probes = settings is None
        app.state.settings = config
        app.state.database_session_factory = factory
        app.state.oidc_token_verifier = token_verifier or OidcTokenVerifier(
            issuer=config.oidc_issuer, audience=config.oidc_audience, jwks_url=config.oidc_jwks_url,
        )
        app.state.contract_vectors = vectors if settings is not None else ContractVectors.from_environment()
        options = rerank_options() if settings is None else None
        app.state.contract_reranker = MeasuredReranker(**options).measured_by(app.state.telemetry) if options else reranker
        summary = payment_summary if settings is not None else configured_payment_summary(app.state.contract_reranker)
        app.state.payment_summary = summary
        app.state.synthesis = None if settings is not None else configured_synthesis(app.state.telemetry)
        app.state.originals = None if settings is not None else Originals.from_environment()
        app.state.contract_cache = ContractCache.configured(registry, enabled=settings is None)
        app.state.query_embedding_failures = Counter(
            "contract_query_embedding_failures", "Queries using lexical fallback after embedding failure", registry=registry,
        )
        app.state.rate_limiter = TenantRateLimiter(redis, key_prefix="contract-workspace") if redis else None
        app.state.metrics = registry
        try:
            yield
        finally:
            app.state.contract_cache.close()
            if app.state.originals is not None:
                app.state.originals.client.close()
            if redis:
                redis.close()
            if payment_summary is None and (close_summary := getattr(summary, "close", None)):
                close_summary()
            if engine is not None:
                engine.dispose()

    application = FastAPI(title="合同档案与智能检索", lifespan=lifespan)
    application.include_router(router)
    application.include_router(administration)
    application.add_middleware(UploadLimit)

    @application.middleware("http")
    async def private_api(request: Request, call_next):
        start = monotonic()
        code = 500
        try:
            response = await call_next(request)
            code = response.status_code
        finally:
            if request.url.path.startswith("/api/"):
                template = getattr(request.scope.get("route"), "path", "unmatched")
                verb = request.method if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE"} else "OTHER"
                request.app.state.telemetry.latency.labels(template, verb, str(code // 100) + "xx").observe(monotonic() - start)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    @application.get("/", include_in_schema=False)
    def page(request: Request):
        issuer = _issuer_origin(request.app.state.settings.oidc_issuer)
        return FileResponse(STATIC / "index.html", headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
            f"connect-src 'self' {issuer}; img-src 'self' data:; frame-src blob:; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        })

    @application.get("/ui/config", include_in_schema=False)
    def ui_config(request: Request):
        config = browser_settings(request)
        config["analysis_provider"] = getattr(request.app.state.synthesis, "provider", None)
        return JSONResponse(config, headers={"Cache-Control": "no-store"})

    @application.get("/ui/assets/{name}", include_in_schema=False)
    def asset(name: str):
        if name not in {"auth.js", "workspace.js", "workspace.css", "operations.js"}:
            raise HTTPException(404, "资源不存在。")
        return FileResponse(AUTH_SCRIPT if name == "auth.js" else STATIC / name,
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @application.get("/health/ready", include_in_schema=False)
    def health(request: Request):
        try:
            with request.app.state.database_session_factory() as session:
                session.scalar(select(ContractTask.id).limit(1))
        except SQLAlchemyError:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    @application.get("/health/dependencies", include_in_schema=False)
    def dependencies(request: Request):
        result = request.app.state.telemetry.checks(request.app.state)
        ready = all(result.values())
        return JSONResponse({"status": "ready" if ready else "degraded", "services": result},
                            status_code=200 if ready else 503, headers={"Cache-Control": "no-store"})

    @application.get("/metrics", include_in_schema=False)
    def metrics(request: Request):
        try:
            request.app.state.telemetry.checks(request.app.state)
            payload = generate_latest(request.app.state.metrics)
        except SQLAlchemyError as exc:
            raise HTTPException(503, "指标暂不可用。") from exc
        return Response(payload, headers={"Content-Type": CONTENT_TYPE_LATEST})

    return application


app = create_app()
