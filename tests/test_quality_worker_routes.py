"""Exercise route selection and evaluation fencing without external services."""
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.verification_models import QualityEvaluationJob
from backend.app.quality.evaluation_worker import QualityEvaluationWorker, QualityRouteError
from backend.app.quality.verification import runtime_config
from backend.app.worker_routes import WorkerRoute
from scripts import run_quality_worker
from test_document_upload_api import api_context
from test_qa_feedback import data
from test_quality_review import opened, review_body, version
from test_quality_verification import cohort, enqueue


def route(name, owned, *, extra=(), collection=None, base=None):
    settings = SimpleNamespace(**(vars(base) if base is not None else {}))
    settings.milvus_uri = "http://test-milvus:19530"
    settings.milvus_collection = collection or name
    settings.milvus_token = "test-only-secret"
    owned = frozenset(owned)
    return WorkerRoute(name, settings, owned.union(extra), owned)


def test_shared_document_uses_writer_and_retired_sources_are_rejected():
    tenant, shared, mes_only = uuid4(), uuid4(), uuid4()
    mes_source = {"source_system_id": "mes"}
    erp = route("erp", [(tenant, shared)], collection="shared")
    mes = route("mes", [(tenant, mes_only)], extra=[(tenant, shared)], collection="shared")
    erp_answer, mes_answer = object(), object()
    worker = QualityEvaluationWorker(None, None, None, routes=((mes, mes_answer), (erp, erp_answer)))

    assert worker.resolve_route(tenant, [str(shared)], {}) == (erp, erp_answer)
    sample = {"input_kind": "manufacturing", "business_context_binding": {"source": mes_source}}
    with pytest.raises(QualityRouteError):
        worker.resolve_route(tenant, [str(shared)], sample)
    with pytest.raises(QualityRouteError):
        worker.resolve_route(uuid4(), [str(shared)], {})
    with pytest.raises(QualityRouteError):
        worker.resolve_route(tenant, ["invalid-uuid"], {})


def test_ambiguous_and_distinct_collection_scopes_cannot_resolve():
    tenant, first, second = uuid4(), uuid4(), uuid4()
    a = route("a", [(tenant, first)])
    b = route("b", [(tenant, second)])
    alias_a = route("alias_a", [(tenant, first)], collection="a")
    for routes, scopes in (
        ((a, b), [str(first), str(second)]),
        ((a, alias_a), [str(first)]),
        ((a, b), []),
    ):
        worker = QualityEvaluationWorker(None, None, None, routes=[(item, None) for item in routes])
        with pytest.raises(QualityRouteError):
            worker.resolve_route(tenant, scopes, {})


def test_routed_worker_executes_real_queued_job_with_selected_service(cohort):
    tenant = cohort.data.current.tenant_id
    kb, unrelated_kb = (item.id for item in cohort.data.bases)
    selected = route("knowledge", [(tenant, kb)], base=cohort.settings)
    unrelated = route("unrelated", [(tenant, unrelated_kb)], base=cohort.settings)
    answer, unused, default = cohort.Answer(), Mock(), Mock()
    queued = enqueue(cohort)
    assert queued.status_code == 201, queued.text
    job_id = queued.json()["id"]
    worker = QualityEvaluationWorker(cohort.factory, cohort.settings, default,
                                     routes=((unrelated, unused), (selected, answer)))

    assert worker.run_once()

    detail = cohort.data.client.get(f"/api/quality/evaluations/{job_id}").json()
    assert detail["status"] == "succeeded", detail.get("error_type")
    assert detail["summary"]["usage"]["calls"] == answer.calls == 2
    unused.answer.assert_not_called()
    default.answer.assert_not_called()
    assert detail["runtime"]["fingerprint"] == runtime_config(selected.settings)["fingerprint"]
    assert [item["name"] for item in detail["runtime"]["worker_routes"]] == ["knowledge"]
    assert [record["worker_route"]["name"] for record in detail["records"]] == ["knowledge"] * 2
    assert selected.settings.milvus_token not in json.dumps(detail)


def test_later_cross_collection_sample_fails_whole_job_before_model(cohort):
    tenant = cohort.data.current.tenant_id
    kb, second_kb = (item.id for item in cohort.data.bases)
    one = route("one", [(tenant, kb)], base=cohort.settings)
    two = route("two", [(tenant, second_kb)], base=cohort.settings)
    first_answer, second_answer = Mock(), Mock()
    case_id = opened(cohort.data, question="跨库问题", all_scopes=True)["case"]["id"]
    approved = cohort.data.client.put(f"/api/quality/cases/{case_id}", json=review_body(evaluation_question="跨库问题"))
    assert approved.status_code == 200, approved.text
    dataset_id = version(cohort.data, [case_id])["id"]
    response = enqueue(cohort, feedback_dataset_id=dataset_id)
    assert response.status_code == 201, response.text
    worker = QualityEvaluationWorker(cohort.factory, cohort.settings, None,
                                     routes=((one, first_answer), (two, second_answer)))

    assert worker.run_once()

    with cohort.factory() as session:
        job = session.get(QualityEvaluationJob, UUID(response.json()["id"]))
        assert (job.status, job.error_type) == ("failed", "QualityRouteError")
        assert job.records_json == []
        assert job.runtime_json == {}
        assert job.summary_json["usage"]["calls"] == 0
    first_answer.answer.assert_not_called()
    second_answer.answer.assert_not_called()


def test_mixed_runtime_records_both_resources_and_cannot_match_a_single_worker():
    tenant = uuid4()
    one = route("one", [(tenant, uuid4())])
    two = route("two", [(tenant, uuid4())])
    worker = QualityEvaluationWorker(None, None, None)
    first, second = ({}, (one, None)), ({}, (two, None))

    reported = worker.routed_runtime([second, first])

    assert reported == worker.routed_runtime([first, second])
    assert reported["fingerprint"] != runtime_config(one.settings)["fingerprint"]
    assert [item["name"] for item in reported["values"]["worker_routes"]] == ["one", "two"]
    assert one.settings.milvus_token not in json.dumps(reported)


@pytest.fixture
def cli_worker(monkeypatch):
    base = SimpleNamespace(database_url="test-db", log_level="INFO")
    cli = SimpleNamespace(
        base=base, load=Mock(), build=Mock(), engine=Mock(), factory=Mock(), worker=Mock(),
    )
    monkeypatch.setattr(run_quality_worker, "Settings", lambda: base)
    monkeypatch.setattr(run_quality_worker, "load_worker_routes", cli.load)
    monkeypatch.setattr(run_quality_worker, "build_answer_service", cli.build)
    monkeypatch.setattr(run_quality_worker, "create_database_engine", cli.engine)
    monkeypatch.setattr(run_quality_worker, "create_session_factory", cli.factory)
    monkeypatch.setattr(run_quality_worker, "QualityEvaluationWorker", cli.worker)
    monkeypatch.setattr(run_quality_worker.signal, "signal", Mock())
    return cli


def test_worker_entrypoint_groups_exact_database_url_for_one_poll_per_queue(cli_worker):
    cli = cli_worker
    db_a = "postgresql://example/app?options=-csearch_path%3Da"
    db_b = "postgresql://example/app?options=-csearch_path%3Db"
    a_base = SimpleNamespace(database_url=db_a)
    b_base = SimpleNamespace(database_url=db_b)
    one = route("one", [(uuid4(), uuid4())], base=a_base)
    two = route("two", [(uuid4(), uuid4())], base=b_base)
    three = route("three", [(uuid4(), uuid4())], base=a_base)
    answers = tuple(object() for _ in range(3))
    engines, workers = [Mock(), Mock()], [Mock(), Mock()]
    factories = [object(), object()]
    cli.load.return_value = (one, two, three)
    cli.build.side_effect = answers
    cli.engine.side_effect = engines
    cli.factory.side_effect = factories
    cli.worker.side_effect = workers

    assert run_quality_worker.main(["--once", "--zero-model-calls"]) == 0

    cli.load.assert_called_once_with(cli.base, milvus_access="read")
    assert [request.args[0] for request in cli.build.call_args_list] == [one.settings, three.settings, two.settings]
    assert cli.engine.call_args_list == [call(db_a), call(db_b)]
    assert cli.factory.call_args_list == [call(engine) for engine in engines]
    assert cli.worker.call_args_list == [
        call(factories[0], one.settings, None, allow_model_calls=False, routes=((one, answers[0]), (three, answers[1]))),
        call(factories[1], two.settings, None, allow_model_calls=False, routes=((two, answers[2]),)),
    ]
    for worker, engine in zip(workers, engines, strict=True):
        worker.run_once.assert_called_once_with()
        engine.dispose.assert_called_once_with()


def test_legacy_worker_once_keeps_base_database_and_no_route(cli_worker):
    cli = cli_worker
    cli.load.return_value = (WorkerRoute("default", cli.base, None),)

    assert run_quality_worker.main(["--once", "--allow-model-calls"]) == 0

    cli.engine.assert_called_once_with(cli.base.database_url)
    cli.build.assert_called_once_with(cli.base)
    cli.worker.assert_called_once_with(cli.factory.return_value, cli.base, cli.build.return_value,
                                       allow_model_calls=True, routes=())
    cli.worker.return_value.run_once.assert_called_once_with()
    cli.engine.return_value.dispose.assert_called_once_with()


@pytest.mark.parametrize("once", [True, False])
def test_database_failure_keeps_polling_other_queues_without_logging_credentials(cli_worker, once, monkeypatch, caplog):
    first = route("first", [(uuid4(), uuid4())], base=SimpleNamespace(database_url="db-first"))
    second = route("second", [(uuid4(), uuid4())], base=SimpleNamespace(database_url="db-second"))
    cli_worker.load.return_value = (first, second)
    stopped, events = Event(), []
    monkeypatch.setattr(run_quality_worker, "Event", lambda: stopped)
    monkeypatch.setattr(stopped, "wait", Mock())

    def failed_queue():
        events.append("first")
        raise SQLAlchemyError("private-do-not-log")

    def working_queue():
        events.append("second")
        if events.count("second") == 2:
            stopped.set()
        return True

    cli_worker.worker.side_effect = [SimpleNamespace(run_once=failed_queue), SimpleNamespace(run_once=working_queue)]
    flags = ["--zero-model-calls", "--once"] if once else ["--zero-model-calls"]

    assert run_quality_worker.main(flags) == int(once)

    assert events == ["first", "second"] * (1 if once else 2)
    assert "SQLAlchemyError" in caplog.text
    assert "private-do-not-log" not in caplog.text
