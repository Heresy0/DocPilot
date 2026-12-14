"""Fenced, non-retrying evaluation worker; no JWTs or commands are stored in jobs."""
import math
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import select

from ..audit_service import AuditService
from ..db.models import KnowledgeBase, User
from ..db.verification_models import QualityEvaluationJob as Job
from ..evaluation.metrics import normalize, score_answer
from ..model_usage import summarize_usage, usage_context
from ..security.principal import Principal
from ..security.retrieval_scope import RetrievalScope
from .capture import capture_snapshot
from .eval_budget import EvaluationBudget, EvaluationStopped, evaluation_budget
from .reviews import ReviewConflict, ReviewStore, digest, utc
from .service import ObservationNotFound
from .verification import VerificationStore, runtime_config


def summarize(records, budget):
    latencies = sorted(row["latency_ms"] for row in records)
    usage = summarize_usage([event for row in records for event in row["usage_events"]])
    partitions = {}
    for role in ("fixed", "feedback"):
        selected = [row for row in records if row["sample"]["role"] == role]
        partitions[role] = {"total": len(selected), "proxy_passed": sum(row["proxy_pass"] for row in selected),
            "false_refusals": sum(row["sample"]["answerable"] and not row["response"]["answerable"] for row in selected),
            "wrong_accepts": sum(not row["sample"]["answerable"] and row["response"]["answerable"] for row in selected)}
    return {"partitions": partitions, "p95_ms": latencies[math.ceil(len(latencies) * .95) - 1] if latencies else None,
        "usage": usage, "budget": budget.snapshot(), "limitation": "本地服务单次运行；字面代理须结合人工复核。失败任务用量为已完成记录小计，完整账本按 job_id 查询。"}


class QualityRouteError(ReviewConflict):
    """A frozen sample cannot be assigned to one configured worker route."""


def route_identity(route):
    return {
        "name": route.name,
        "milvus_sha256": digest([route.settings.milvus_uri, route.settings.milvus_collection]),
    }


class RoutedReviewStore(ReviewStore):
    def __init__(self, session, principal, settings, resolve_route):
        super().__init__(session, principal, settings)
        self.resolve_route = resolve_route

    def eligibility(self, case, run, feedback):
        if case is None or case.sample_status != "approved" or case.review_status != "confirmed":
            return super().eligibility(case, run, feedback)
        revision = self.revision(case)
        if revision is None:
            return super().eligibility(case, run, feedback)
        route, _ = self.resolve_route(run.tenant_id, self.scopes(run), revision.payload_json)
        return ReviewStore(self.session, self.principal, route.settings).eligibility(case, run, feedback)


# 后台领取评测任务。按任务申请者的有效授权逐题调用问答服务，写回评测结果供人工复核和发布检查。
class QualityEvaluationWorker:
    def __init__(self, session_factory, settings, answer_service, *, allow_model_calls=True, routes=()):
        self.factory, self.settings, self.answer = session_factory, settings, answer_service
        self.allow_model_calls = allow_model_calls
        self.routes = tuple(routes)

    def resolve_route(self, tenant_id, source_groups, sample):
        if not isinstance(source_groups, (list, tuple)) or not source_groups:
            raise QualityRouteError("评测样本缺少明确的知识库范围。")
        try:
            scopes = frozenset((tenant_id, UUID(value)) for value in source_groups)
        except (AttributeError, TypeError, ValueError):
            raise QualityRouteError("评测样本的知识库范围无效。") from None
        matches = [(route, answer) for route, answer in self.routes if scopes <= route.scopes]
        if not matches or len({(route.settings.milvus_uri, route.settings.milvus_collection)
                               for route, _ in matches}) != 1:
            raise QualityRouteError("评测样本的知识库不能由同一向量资源处理。")

        if sample.get("input_kind", "document") != "document":
            raise QualityRouteError("该来源已停用，无法创建评测。")
        if len(matches) > 1:
            # 文档样本没有上游来源绑定，共享读范围由其原始写入归属消歧。
            matches = [(route, answer) for route, answer in matches
                       if route.write_scopes is not None and scopes <= route.write_scopes]
        if len(matches) != 1:
            raise QualityRouteError("评测样本无法匹配唯一的资源和已登记来源。")
        return matches[0]

    def verification_store(self, session, principal):
        store = VerificationStore(session, principal, self.settings)
        if self.routes:
            store.reviews = RoutedReviewStore(session, principal, self.settings, self.resolve_route)
        return store

    def routed_runtime(self, plan):
        selected = {route.name: route for _, (route, _) in plan}
        uses = [dict(route_identity(route), runtime=runtime_config(route.settings))
                for _, route in sorted(selected.items())]
        first = uses[0]["runtime"]
        if all(use["runtime"]["fingerprint"] == first["fingerprint"]
               and use["milvus_sha256"] == uses[0]["milvus_sha256"] for use in uses):
            # 单一运行环境仍可与现有平台的发布检查口径比较。
            return dict(first, worker_routes=uses)
        common = {key: value for key, value in first["values"].items()
                  if all(use["runtime"]["values"].get(key) == value for use in uses)}
        values = dict(common, worker_routes=uses)
        return {"values": values, "fingerprint": digest(values)}

    def principal(self, session, job):
        user = session.scalar(select(User).where(User.id == job.requested_by_user_id,
            User.tenant_id == job.tenant_id, User.status == "active"))
        if user is None: raise ObservationNotFound()
        return Principal(user.id, user.tenant_id, user.external_subject)

    def active(self, session, job_id, token):
        # 写结果和续租共用这一检查，取消或回收后旧 Worker 的令牌立即失效。
        job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
        if (job is None or job.status != "running" or job.lease_token != token or
                job.lease_expires_at is None or utc(job.lease_expires_at) <= datetime.now(UTC)):
            raise EvaluationStopped("lease_lost_or_cancelled")
        return job

    def guard(self, job_id, token, sample=None, assignment=None):
        with self.factory() as session:
            job = self.active(session, job_id, token)
            principal = self.principal(session, job)
            selected = None
            # 单题执行期间只复核当前样本，收尾时再复核任务的全部输入。
            if sample is None:
                self.verification_store(session, principal).get_job(job.id, require_current=True)
            else:
                settings = self.settings
                if self.routes:
                    selected = self.resolve_route(job.tenant_id, sample.get("source_groups"), sample)
                    if assignment is not None and selected[0] is not assignment[0]:
                        raise QualityRouteError("评测样本对应的 Worker 路由已变化。")
                    settings = selected[0].settings
                store = VerificationStore(session, principal, settings)
                case, run, feedback = store.reviews.get_case(UUID(sample["id"][3:]))
                if self.routes and store.reviews.scopes(run) != sample["source_groups"]:
                    raise ReviewConflict("评测样本的知识库范围已变化。")
                eligible, _ = store.reviews.eligibility(case, run, feedback)
                if (not eligible or case.revision != sample["provenance"]["case_revision"] or
                        case.source_binding != sample["provenance"]["source_binding"]):
                    raise ReviewConflict("评测样本或权限已变化。")
            job.lease_expires_at = datetime.now(UTC) + timedelta(seconds=180)
            session.commit()
            return selected

    def recover_stale(self):
        with self.factory() as session:
            rows = session.scalars(select(Job).where(Job.status == "running",
                Job.lease_expires_at <= datetime.now(UTC)).with_for_update(skip_locked=True))
            for job in rows:
                job.status, job.active_slot, job.error_type = "failed", None, "worker_lease_expired"
                job.lease_token, job.lease_expires_at = None, None
                job.finished_at = datetime.now(UTC)
            session.commit()

    def claim(self):
        with self.factory() as session:
            query = select(Job).where(Job.status == 'queued')
            if not self.allow_model_calls:
                query = query.where(Job.budget_json['allow_model_calls'].as_boolean().is_(False),
                    Job.budget_json['max_model_calls'].as_integer() == 0, Job.budget_json['max_tokens'].as_integer() == 0)
            job = session.scalar(query.order_by(Job.created_at, Job.id)
                                 .with_for_update(skip_locked=True).limit(1))
            if job is None: return None
            job.status, job.lease_token = "running", uuid4().hex
            job.started_at = datetime.now(UTC)
            job.lease_expires_at = job.started_at + timedelta(seconds=180)
            if not self.routes:
                job.runtime_json = runtime_config(self.settings)
            session.commit()
            return job.id, job.lease_token, dict(job.budget_json)

    def prepare(self, job_id, token):
        with self.factory() as session:
            job = self.active(session, job_id, token)
            if utc(job.started_at) - utc(job.created_at) > timedelta(hours=1):
                raise ReviewConflict("排队授权已过期，请重新创建任务。")
            principal = self.principal(session, job)
            store = self.verification_store(session, principal)
            samples, inputs, _ = store.inputs(job.fixed_dataset_id, job.feedback_dataset_id)
            if inputs != job.inputs_json: raise ReviewConflict("任务输入指纹已变化。")
            return samples

    def prepare_routes(self, job_id, token, samples):
        if not self.routes:
            return [(sample, None) for sample in samples]
        with self.factory() as session:
            job = self.active(session, job_id, token)
            plan = [(sample, self.resolve_route(job.tenant_id, sample.get("source_groups"), sample))
                    for sample in samples]
            if plan:
                job.runtime_json = self.routed_runtime(plan)
                session.commit()
            return plan

    def evaluate(self, job_id, token, sample, assignment=None):
        selected = self.guard(job_id, token, sample, assignment)
        settings, answer_service = self.settings, self.answer
        if selected is not None:
            route, answer_service = selected
            settings = route.settings
        with self.factory() as session:
            job = session.get(Job, job_id)
            principal = self.principal(session, job)
            ids = frozenset(UUID(value) for value in sample["source_groups"])
            names = tuple(session.execute(select(KnowledgeBase.id, KnowledgeBase.name).where(
                KnowledgeBase.tenant_id == job.tenant_id, KnowledgeBase.id.in_(ids))).all())
            scope = RetrievalScope(tenant_id=job.tenant_id, knowledge_base_ids=ids, knowledge_base_names=names)
            request_id = uuid4().hex
            started = perf_counter()
            with usage_context(scope=scope, session=session, settings=settings, request_id=request_id,
                               actor_user_id=principal.user_id, job_id=job.id) as usage, capture_snapshot(scope, sample["question"]) as capture:
                if sample.get("input_kind", "document") == "document":
                    response = answer_service.answer(sample["question"], scope=scope, session=session)
                else:
                    raise ReviewConflict("未知评测输入类型。")
            elapsed = (perf_counter() - started) * 1000
            reported = response.timings.total_ms if response.timings is not None else elapsed
            latency = reported if math.isfinite(reported) and reported >= 0 else elapsed
            if capture is None:
                raise ReviewConflict("评测未启用快照采集。")
            status, snapshot = capture.freeze()
            context = (snapshot.get("context") or {}).get("items", [])
            answer = response.model_dump(mode="json")
            metrics = score_answer(sample, answer, context)
            forbidden = [claim for claim in sample.get("forbidden_claims", []) if normalize(claim) in normalize(answer["answer"])]
            record = {"sample": sample, "request_id": request_id, "response": answer, "context": context,
                "observations_complete": status == "captured", "metrics": metrics, "forbidden_matches": forbidden,
                "proxy_pass": bool(metrics["automatic_proxy_pass"] and not forbidden and status == "captured"),
                "latency_ms": latency, "usage_events": usage.events}
            runtime = runtime_config(settings)
            if selected is not None:
                record["worker_route"] = runtime["worker_route"] = route_identity(selected[0])
            record["response_binding"] = digest({"sample": sample, "response": answer, "context": context,
                "runtime": runtime})
            session.rollback()  # 评测过程不写入问答和会话的业务状态。
            return record

    def progress(self, job_id, token, records, budget, *, final=False, error=None):
        with self.factory() as session:
            job = self.active(session, job_id, token)
            job.records_json, job.summary_json = list(records), summarize(records, budget)
            if final:
                job.status, job.active_slot = ("failed" if error else "succeeded"), None
                job.error_type = error
                job.finished_at = datetime.now(UTC)
                job.lease_token, job.lease_expires_at = None, None
                AuditService(session).add(tenant_id=job.tenant_id, actor_user_id=None,
                    action="quality.evaluation_finished", resource_type="quality", resource_id=job.id,
                    outcome="failed" if error else "success", details={"reason": error or "completed"})
            else:
                job.lease_expires_at = datetime.now(UTC) + timedelta(seconds=180)
            session.commit()

    # 处理一次队列领取。有任务被领取时返回 True，执行结果另存到任务记录。
    def run_once(self):
        self.recover_stale()
        claimed = self.claim()
        if claimed is None: return False
        job_id, token, limits = claimed
        if not self.allow_model_calls:
            limits = dict(limits, max_model_calls=0, max_tokens=0)
        budget, records = EvaluationBudget(limits), []
        try:
            samples = self.prepare(job_id, token)
            if len(samples) > limits["max_cases"]: raise ReviewConflict("样本数量超过预算。")
            plan = self.prepare_routes(job_id, token, samples)
            with evaluation_budget(budget):
                for sample, assignment in plan:
                    budget.check()
                    budget.guard = lambda sample=sample, assignment=assignment: self.guard(job_id, token, sample, assignment)
                    record = self.evaluate(job_id, token, sample, assignment)
                    budget.check()
                    records.append(record)
                    self.progress(job_id, token, records, budget)
            self.guard(job_id, token)
            self.progress(job_id, token, records, budget, final=True)
        except Exception as exc:  # noqa: BLE001 - 记录任务失败且不泄露模型响应或凭据。
            # 错误记录过滤凭据、供应商响应正文及任意模型文本。
            try: self.progress(job_id, token, records, budget, final=True, error=type(exc).__name__)
            except EvaluationStopped: pass  # 任务被取消或回收后，当前 Worker 将失去写入资格。
        return True
