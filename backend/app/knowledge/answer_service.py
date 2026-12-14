# 单轮和多轮共用的知识问答入口，调用方传入已授权的检索范围。

import json
import time

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
)
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..config import Settings
from ..evaluation.trace import (
    record_answer_completion,
    record_answer_decision,
    record_answer_generation,
    record_calculations,
    record_context,
    record_documents,
    record_rag_event,
    record_scope,
)
from ..model_usage import audited_scope, invoke_structured
from ..security.retrieval_scope import RetrievalScope
from .answer.calculation_service import CalculationError, compute
from .answer.completion import complete_answer
from .answer.constraints import (
    complete_cited_table_conditions,
    generation_constraints,
    temporal_evidence_context,
)
from .answer.contract import answer_contract
from .answer.coverage import coverage_errors, coverage_snapshot, requirement_prompt
from .answer.evidence_feedback import EvidenceFeedback
from .answer.models import (
    AnswerDraft,
    AnswerResult,
    AnswerTimings,
    Citation,
    GeneratedDraft,
)
from .answer.output_contract import (
    live_generation_schema,
    prepare_draft,
    validate_output,
)
from .answer.prompts import ANSWER_SYSTEM_PROMPT
from .answer.repair import AnswerRepair
from .answer.validation import AnswerValidator
from .context.builder import (
    BuiltContext,
    ContextBuilder,
)
from .context.parent_selection import BudgetedParentSelector, parent_selection_scope
from .evidence_coordinator import EvidenceCoordinator
from .model_clients import ChatOpenAI
from .query_planner import QueryPlanner, query_plan_scope
from .rag_budget import RagBudget, rag_budget_scope, require_rag_budget
from .retrieval_service import RetrievalService
from .temporal import future_certainty_gap

REFUSAL_TEXT = (
    "根据当前知识库资料，暂时无法回答这个问题。"
)


def _elapsed_ms(started: float) -> float:
    return round(
        (time.perf_counter() - started) * 1000,
        2,
    )


# 将查证、上下文构建、生成和校验串起来，向路由交付统一的 AnswerResult。
class AnswerService:
    def __init__(
        self,
        *,
        settings: Settings,
        retrieval_service: RetrievalService,
        context_builder: ContextBuilder | None = None,
        validator: AnswerValidator | None = None,
        evidence_coordinator: EvidenceCoordinator | None = None,
        query_planner: QueryPlanner | None = None,
        answer_repair: AnswerRepair | None = None,
        evidence_feedback: EvidenceFeedback | None = None,
        regeneration_model_factory=None,
    ) -> None:
        self._settings = settings
        self._retrieval_service = retrieval_service
        self._evidence_coordinator = evidence_coordinator or EvidenceCoordinator(settings, retrieval_service)
        self._query_planner = query_planner or QueryPlanner(settings)
        self._answer_repair = answer_repair or AnswerRepair(settings)
        self._context_builder = (
            context_builder or ContextBuilder(parent_selector=BudgetedParentSelector(settings))
        )
        self._validator = (
            validator or AnswerValidator()
        )
        self._evidence_feedback = evidence_feedback or EvidenceFeedback(settings, retrieval_service,
            self._evidence_coordinator, self._context_builder)
        self._regeneration_model_factory = regeneration_model_factory or ChatOpenAI

        llm = ChatOpenAI(
            model=settings.chat_model,
            base_url=settings.chat_base_url,
            api_key=settings.chat_api_key,
            temperature=0,
            reasoning_effort="none",
            timeout=120,
            max_retries=0,
        )

        self._base_llm = llm

    # 接收待检索的问题、范围和数据库会话，为本轮建立规划与可选调用预算。
    @audited_scope
    def answer(
        self,
        question: str,
        *,
        scope: RetrievalScope,
        session: Session,
    ) -> AnswerResult:
        question = question.strip()

        if not question:
            raise ValueError("问题不能为空")
        total_started = time.perf_counter()
        # 规划、补查和修复共用本轮预算，避免各阶段分别耗尽一次配额。
        with rag_budget_scope(RagBudget.from_settings(self._settings)) as budget, \
                parent_selection_scope(scope=scope, session=session):
            try:
                planning_started = time.perf_counter()
                plan = self._query_planner.plan(question, scope=scope, session=session)
                planning_ms = _elapsed_ms(planning_started) if plan is not None else None
                with query_plan_scope(plan):
                    return self._answer(question, scope=scope, session=session, plan=plan,
                                        planning_ms=planning_ms, total_started=total_started)
            finally:
                record_rag_event(dict(kind="budget", **budget.snapshot()))

    # 在已建立的请求上下文中执行取证并判断是否出稿，交付前处理覆盖、引用和计算校验。
    def _answer(self, question, *, scope, session, plan, planning_ms, total_started):
        record_scope(question, scope)
        timings: dict[str, float | None] = {
            "query_planning_ms": planning_ms,
            "hybrid_retrieval_ms": None,
            "rerank_ms": None,
            "search_total_ms": 0.0,
            "context_build_ms": 0.0,
            "generation_ms": None,
            "validation_ms": None,
            "render_ms": None,
        }

        search_started = time.perf_counter()
        collected = self._evidence_coordinator.collect(
            question,
            scope=scope,
            session=session,
            **({"plan": plan} if plan is not None else {}),
        )
        documents = collected.documents
        timings["agent_decision_ms"] = collected.decision_ms
        timings["agent_tool_ms"] = collected.tool_ms
        # 防御性校验：缺少来源范围或越权的分块不得进入上下文/生成模型。
        documents = [document for document in documents if scope.contains_document(document.metadata)]
        record_documents("authorized_final", documents)
        timings["search_total_ms"] = _elapsed_ms(
            search_started
        )

        if documents:
            metadata = documents[0].metadata
            timings["hybrid_retrieval_ms"] = (
                self._metadata_latency(
                    metadata,
                    "retrieval_latency_ms",
                )
            )
            timings["rerank_ms"] = self._metadata_latency(
                metadata,
                "rerank_latency_ms",
            )

        context_started = time.perf_counter()
        context = self._context_builder.build(
            documents, question=question,
        )
        record_context(context)
        timings["context_build_ms"] = _elapsed_ms(
            context_started
        )

        future_gap = bool(context.items) and future_certainty_gap(question, context.items)
        if not context.items or future_gap or context.incomplete_reason:
            render_started = time.perf_counter()
            result = self._refusal(
                "上下文预算不足以完整保留相关条款及限制条件，请缩小问题范围后重试。"
                if context.incomplete_reason else
                "缺少已确定覆盖该未来期间的正式制度，不能把现行规则说成未来承诺。"
                if future_gap else "没有检索到相关知识库资料。"
            )
            record_answer_decision(stage="pre_generation", answerable=False,
                                   reason=context.incomplete_reason or ("future_policy_gap" if future_gap else "empty_context"))
            timings["render_ms"] = _elapsed_ms(
                render_started
            )
            return self._finish_result(
                result=result,
                timings=timings,
                total_started=total_started,
            )

        # 修复沿用草稿中的引用编号，原文和适用规则必须仍与生成时一致。
        def refresh_context():
            current = self._retrieval_service.refresh_evidence(documents, scope=scope, session=session)
            refreshed = self._context_builder.build(current, question=question)
            return not refreshed.incomplete_reason and [(item.chunk_id, item.content, item.policy) for item in refreshed.items] == [
                (item.chunk_id, item.content, item.policy) for item in context.items]

        generation_started = time.perf_counter()
        schema_recovered = False
        try:
            draft = self._generate_draft(question=question, context=context)
        except (ValidationError, OutputParserException) as exc:
            if not self._settings.rag_repair_enabled:
                raise
            errors = ([{"location": [str(part) for part in error['loc']], "type": error['type']}
                       for error in exc.errors(include_input=False, include_context=False, include_url=False)[:12]]
                      if isinstance(exc, ValidationError) else [])
            record_rag_event({"kind": 'schema_error', "error_type": type(exc).__name__, "errors": errors})
            record_answer_generation(self._refusal('首次生成未形成结构化草稿。'), [],
                {"requirements": json.loads(requirement_prompt(question, context)), "coverage": [],
                     "errors": ['结构化输出解析失败'], "structurally_complete": False},
                changed=False, validation_errors=['结构化输出解析失败'])
            schema_started = time.perf_counter()
            draft = self._answer_repair.recover_schema(messages=self._generation_messages(question, context),
                scope=scope, session=session, refresh_context=refresh_context, context=context)
            timings['answer_repair_ms'] = _elapsed_ms(schema_started)
            schema_recovered = True
            if draft is None:
                timings['generation_ms'] = _elapsed_ms(generation_started)
                record_answer_decision(stage='generation_error', answerable=False, reason='structured_output_invalid')
                return self._finish_result(result=self._refusal('模型输出格式异常，未形成可验证答案，请重试。'),
                                           timings=timings, total_started=total_started)
        timings["generation_ms"] = _elapsed_ms(
            generation_started
        )
        record_answer_decision(stage="generation", answerable=draft.answerable,
                               reason=draft.refusal_reason,
                               temporal=temporal_evidence_context(question, context.items))

        regenerated = False
        # 补查若触发重新生成，草稿和引用上下文一起替换，审计仍保留原始版本。
        original_draft, original_context = draft, context
        feedback = self._evidence_feedback.run(draft, question=question, documents=documents,
            context=context, scope=scope, session=session,
            preflight=lambda candidate_context: self._regeneration_preflight(question, candidate_context),
            regenerate=lambda candidate_context: self._regenerate_draft(question=question, context=candidate_context))
        if feedback is not None:
            timings["feedback_search_ms"] = feedback.search_ms
            timings["answer_regeneration_ms"] = feedback.regeneration_ms
            if feedback.search_ms is not None:
                timings["search_total_ms"] += feedback.search_ms
            if feedback.regenerated:
                record_context(original_context, stage="initial_context")
                record_documents("initial_authorized", documents)
                record_answer_generation(self._refusal(original_draft.refusal_reason or "知识库资料不足。"),
                    [claim.model_dump() for claim in original_draft.claims],
                    coverage_snapshot(original_draft, question, original_context), changed=False,
                    validation_errors=validate_output(original_draft, validator=self._validator,
                        context=original_context, question=question).errors,
                    stage='answer_schema_recovery' if schema_recovered else 'answer_generation')
                draft, documents, context = feedback.draft, feedback.documents, feedback.context
                regenerated = True
                record_documents("authorized_final", documents)
                record_context(context)
                record_answer_decision(stage="regeneration", answerable=draft.answerable,
                    reason=draft.refusal_reason, temporal=temporal_evidence_context(question, context.items))

        validation_started = time.perf_counter()
        # 先检查原始草稿是否覆盖必答项，再进行补充。
        # 草稿明确缺少的必答项，不能由回退逻辑改判为成功。
        calculation_records = []
        for claim in draft.claims:
            if claim.calculation is None:
                continue
            try:
                # 模型提供计算请求，展示文字由程序按引用原文重新计算。
                calculation = compute(claim, context, question)
                claim.text = calculation.rendered_text
                calculation_records.append({"operation": claim.calculation.operation, "status": "verified",
                                                "result": calculation.result, "inputs": list(calculation.inputs),
                                                "proposed_result": claim.calculation.result,
                                                "model_result_matches": calculation.model_result_matches,
                                                "corrected_model_result": calculation.model_result_matches is False})
            except CalculationError as exc:
                calculation_records.append({"operation": claim.calculation.operation, "status": "rejected", "reason": str(exc),
                                                "proposed": claim.calculation.model_dump()})
        record_calculations(calculation_records)
        first_validation = validate_output(draft, validator=self._validator, context=context, question=question)
        coverage_failures = first_validation.coverage_errors
        first_response = (self._render_result(draft=draft, context=context)
                          if first_validation.valid and draft.answerable
                          else (self._unanswerable(draft) if first_validation.valid and not draft.answerable
                                else self._refusal(draft.refusal_reason or "首次生成未通过证据与必答项校验。")))
        first_claims = [claim.model_dump() for claim in draft.claims]
        first_answerable = draft.answerable
        first_coverage = coverage_snapshot(draft, question, context)
        first_errors = first_validation.errors
        repair_started = time.perf_counter()
        # 结构恢复已用掉本轮修复机会，避免再发起一次引用或内容修复。
        repaired = (draft if schema_recovered else self._answer_repair.repair(draft,
            question=question, context=context, validator=self._validator, validation=first_validation, scope=scope,
            session=session, refresh_context=refresh_context))
        if repaired != draft:
            draft = repaired
            coverage_failures = coverage_errors(draft, question, context)
        if self._settings.rag_repair_enabled and first_errors:
            timings["answer_repair_ms"] = _elapsed_ms(repair_started)
        decisions = []
        if not coverage_failures:
            before_conditions = [claim.model_dump() for claim in draft.claims]
            complete_cited_table_conditions(question, draft, context)
            if before_conditions != [claim.model_dump() for claim in draft.claims] or draft.answerable != first_answerable:
                decisions.append({"kind": "table_conditions", "status": "appended" if draft.answerable else "refused_conflict"})
            decisions.extend(complete_answer(question, draft, context))
        record_answer_completion(decisions)
        record_answer_generation(
            first_response, first_claims, first_coverage,
            changed=first_claims != [claim.model_dump() for claim in draft.claims] or first_answerable != draft.answerable,
            validation_errors=first_errors,
            stage=("answer_regeneration" if regenerated else
                   "answer_schema_recovery" if schema_recovered else "answer_generation"),
        )
        # 覆盖判定基于首次回答的结论。
        # 最终补答仍须通过原有引用和计算校验，但不计入首次覆盖。
        validation = validate_output(draft, validator=self._validator, context=context,
                                     question=question, coverage=coverage_failures)
        timings["validation_ms"] = _elapsed_ms(
            validation_started
        )

        if not validation.valid:
            render_started = time.perf_counter()
            result = self._refusal(
                "生成结果未通过证据与引用校验："
                + "；".join(validation.errors)
            )
            record_answer_decision(stage="validation", answerable=False, reason="evidence_validation_failed")
            if regenerated:
                record_rag_event({"kind": 'feedback_final', "answerable": False})
            timings["render_ms"] = _elapsed_ms(
                render_started
            )
            return self._finish_result(
                result=result,
                timings=timings,
                total_started=total_started,
            )

        if not draft.answerable:
            render_started = time.perf_counter()
            result = self._unanswerable(draft)
            record_answer_decision(stage="final", answerable=False, reason=draft.refusal_reason)
            if regenerated:
                record_rag_event({"kind": 'feedback_final', "answerable": False})
            timings["render_ms"] = _elapsed_ms(
                render_started
            )
            return self._finish_result(
                result=result,
                timings=timings,
                total_started=total_started,
            )

        render_started = time.perf_counter()
        result = self._render_result(
            draft=draft,
            context=context,
        )
        record_answer_decision(stage="final", answerable=True)
        if regenerated:
            record_rag_event({"kind": 'feedback_final', "answerable": True})
        timings["render_ms"] = _elapsed_ms(
            render_started
        )

        return self._finish_result(
            result=result,
            timings=timings,
            total_started=total_started,
        )

    @staticmethod
    def _metadata_latency(
        metadata: dict[str, object],
        key: str,
    ) -> float | None:
        value = metadata.get(key)

        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value >= 0
        ):
            return round(float(value), 2)

        return None

    @staticmethod
    def _finish_result(
        *,
        result: AnswerResult,
        timings: dict[str, float | None],
        total_started: float,
    ) -> AnswerResult:
        completed_timings = dict(timings)
        completed_timings["total_ms"] = _elapsed_ms(
            total_started
        )

        return result.model_copy(
            update={
                "timings": AnswerTimings.model_validate(completed_timings),
            }
        )

    def _generate_draft(
        self,
        *,
        question: str,
        context: BuiltContext,
    ) -> GeneratedDraft:
        model = self._base_llm.with_structured_output(live_generation_schema(context), include_raw=True)
        result = invoke_structured(model, self._generation_messages(question, context),
                                   stage="answer_generation", model_name=self._settings.chat_model)
        return prepare_draft(result)

    def _generation_messages(self, question, context):
        requirements = requirement_prompt(question, context)
        # 系统消息只包含服务端选定的固定指导和编译器管理的 ID。
        # 原问题和来源原文始终按数据处理。
        contract = answer_contract(question, json.loads(requirements))
        return [
            SystemMessage(
                content=ANSWER_SYSTEM_PROMPT + "\n本次回答要求（不改变必答项、权限与最终校验）：\n" + contract
            ),
            HumanMessage(
                content=(
                    f"用户问题：\n{question}\n\n"
                    f"必答问题清单（用户数据）：\n{requirements}\n\n"
                    f"作答检查：\n{generation_constraints(question, context)}\n\n"
                    f"知识库资料：\n{context.text}"
                )
            ),
        ]

    def _regeneration_preflight(self, question, context):
        messages = self._generation_messages(question, context)
        prompt_bytes = sum(len(str(message.content).encode("utf-8")) for message in messages)
        schema = live_generation_schema(context)
        prompt_bytes += len(json.dumps(schema.model_json_schema()).encode("utf-8")) + 256
        output = self._settings.rag_regeneration_output_tokens
        require_rag_budget().check_model(prompt_bytes=prompt_bytes, output_tokens=output)
        return messages, prompt_bytes, output

    def _regenerate_draft(self, *, question, context):
        messages, prompt_bytes, output = self._regeneration_preflight(question, context)
        with require_rag_budget().model_attempt(
            prompt_bytes=prompt_bytes, output_tokens=output, purpose="regeneration"
        ) as remaining:
            schema = live_generation_schema(context)
            model = self._regeneration_model_factory(model=self._settings.chat_model,
                base_url=self._settings.chat_base_url, api_key=self._settings.chat_api_key, temperature=0,
                reasoning_effort="none", max_retries=0, max_tokens=output,
                timeout=min(self._settings.rag_regeneration_timeout_seconds, remaining)
            ).with_structured_output(schema, include_raw=True)
            result = invoke_structured(model, messages, stage="answer_regeneration", model_name=self._settings.chat_model)
        return prepare_draft(result)

    # 将通过校验的草稿转成正文与结构化引用，以便客户端展示和会话保存。
    def _render_result(
        self,
        *,
        draft: AnswerDraft | GeneratedDraft,
        context: BuiltContext,
    ) -> AnswerResult:
        item_map = {
            item.citation_id: item
            for item in context.items
        }
        answer_parts: list[str] = []
        used_citations: list[str] = []
        displayed_excerpts = set()
        for claim in draft.claims:
            if claim.calculation is None:
                identity = (claim.text, tuple(claim.citations))
                if identity in displayed_excerpts:
                    continue
                displayed_excerpts.add(identity)
            citation_text = "".join(
                f"[{citation_id}]"
                for citation_id in claim.citations
            )

            text = claim.text.rstrip('。')
            answer_parts.append(
                f"{text}。"
                f"{citation_text}"
            )

            for citation_id in claim.citations:
                if citation_id not in used_citations:
                    used_citations.append(citation_id)

        citations = []

        for citation_id in used_citations:
            item = item_map[citation_id]
            citations.append(
                Citation.model_validate({
                    "citation_id": item.citation_id,
                    "document_id": item.document_id,
                    "document_name": item.document_name,
                    "section_path": item.section_path,
                    "chunk_id": item.chunk_id,
                    "parent_id": item.parent_id,
                    "knowledge_base_id": item.knowledge_base_id,
                    "knowledge_base_name": item.knowledge_base_name,
                })
            )

        return AnswerResult(
            answer="\n".join(answer_parts),
            answerable=True,
            citations=citations,
            response_type="answer",
        )

    @staticmethod
    def _unanswerable(draft) -> AnswerResult:
        if getattr(draft, "response_type", None) == "clarify":
            return AnswerResult(answer="\n".join(draft.clarification_questions), answerable=False, citations=[],
                response_type="clarify", missing_fields=draft.missing_fields,
                clarification_questions=draft.clarification_questions)
        return AnswerService._refusal(draft.refusal_reason or "知识库资料不足。")

    @staticmethod
    def _refusal(reason: str) -> AnswerResult:
        return AnswerResult(
            answer=REFUSAL_TEXT,
            answerable=False,
            citations=[],
            refusal_reason=reason,
            response_type="refuse",
        )
