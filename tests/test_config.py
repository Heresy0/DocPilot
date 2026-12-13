import asyncio
import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from backend.app.config import Settings


@pytest.fixture
def application_environment(monkeypatch):
    active = {
        "DATABASE_URL": "postgresql+psycopg://test:test@127.0.0.1/test",
        "REDIS_URL": "redis://127.0.0.1:6379/0",
        "OIDC_ISSUER": "https://identity.example.invalid/realms/test",
        "OIDC_AUDIENCE": "test-api",
        "OIDC_JWKS_URL": "https://identity.example.invalid/certs",
        "DASHSCOPE_MODEL": "test-chat",
        "DASHSCOPE_BASE_URL": "https://models.example.invalid/v1",
        "DASHSCOPE_API_KEY": "test-placeholder",
        "DASHSCOPE_EMBEDDING_MODEL": "test-embedding",
        "DASHSCOPE_RERANK_MODEL": "test-rerank",
        "DASHSCOPE_RERANK_URL": "https://models.example.invalid/rerank",
        "RERANK_TIMEOUT_SECONDS": "5",
        "MODEL_USAGE_PRICES_JSON": "{}",
        "MILVUS_TOKEN": "test_reader:test-placeholder",
        "MILVUS_TOKEN_FILE": "",
        "MILVUS_WORKER_TOKEN_FILE": "",
    }
    for name, value in active.items():
        monkeypatch.setenv(name, value)
    for name in ("DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "OSS_REGION", "OSS_ENDPOINT",
                 "OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET", "OSS_BUCKET"):
        monkeypatch.delenv(name, raising=False)
    return active


def test_settings_only_require_active_rag_services(application_environment):
    settings = Settings()
    assert settings.chat_model == "test-chat"
    assert settings.embedding_model == "test-embedding"
    assert not hasattr(settings, "summary_model") and not hasattr(settings, "database_path")


def test_manufacturing_publisher_settings_require_explicit_library_uuids(application_environment):
    first, second = uuid4(), uuid4()
    key = "MANUFACTURING_SHARED_LIBRARY_PUBLISHER_KB_IDS"
    assert Settings(environ=application_environment).manufacturing_publisher_kb_ids == frozenset()
    settings = Settings(environ={**application_environment, key: f"{first}, {second}"})
    assert settings.manufacturing_publisher_kb_ids == {first, second}
    with pytest.raises(RuntimeError, match="发布端知识库 ID"):
        Settings(environ={**application_environment, key: f"{first},invalid"})


def test_unified_erp_publishes_mes_subscriptions_without_enabling_other_workspaces(
    application_environment, monkeypatch, tmp_path,
):
    from fastapi import FastAPI
    from backend.app import unified

    subscribed, explicit = uuid4(), uuid4()
    role_key = "MANUFACTURING_SHARED_LIBRARY_PUBLISHER_KB_IDS"
    process_env = {**application_environment, role_key: str(explicit)}
    for name in ("erp", "mes", "knowledge"):
        env = tmp_path / f"{name}.env"
        values = {
            "DATABASE_URL": f"postgresql://{name}",
            "REDIS_URL": f"redis://{name}",
        }
        if name == "mes":
            values.update(
                MANUFACTURING_SHARED_LIBRARY_SOURCE_DATABASE_URL="postgresql://erp-read",
                MANUFACTURING_SHARED_LIBRARY_KB_IDS=str(subscribed),
                MANUFACTURING_SHARED_LIBRARY_SOURCE_STORAGE_DIR=str(tmp_path / "shared-documents"),
            )
        env.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
        process_env[f"UNIFIED_{name.upper()}_ENV_FILE"] = str(env)

    captured = {}

    def capture(settings, *, configure_logging):
        assert not configure_logging
        captured[settings.database_url] = settings
        return FastAPI()

    monkeypatch.setattr(unified, "create_app", capture)
    monkeypatch.setattr(unified, "configure_application_logging", lambda level: None)
    app = unified.create_unified_app(environ=process_env)

    async def check():
        async with app.router.lifespan_context(app):
            assert captured["postgresql://erp"].manufacturing_publisher_kb_ids == {subscribed, explicit}
            assert captured["postgresql://mes"].shared_manufacturing_kb_ids == {subscribed}
            assert not captured["postgresql://mes"].manufacturing_publisher_kb_ids
            assert not captured["postgresql://knowledge"].manufacturing_publisher_kb_ids

    asyncio.run(check())


def test_workspace_settings_use_only_their_mapping(application_environment, tmp_path):
    erp_environment = {**application_environment, "OIDC_AUDIENCE": "erp-api",
                       "DOCUMENT_STORAGE_URI_ROOT": str(tmp_path / "originals"),
                       "DOCUMENT_LIST_CACHE_REDIS_URL": "redis://cache.test/0",
                       "DOCUMENT_LIST_CACHE_NAMESPACE": "erp"}
    erp = Settings(environ=erp_environment)
    mes = Settings(environ={**application_environment, "OIDC_AUDIENCE": "mes-api"})

    erp_environment["OIDC_AUDIENCE"] = "replacement-api"
    assert erp.oidc_audience == erp.environ["OIDC_AUDIENCE"] == "erp-api"
    assert erp.document_storage_uri_root == tmp_path / "originals"
    assert erp.document_list_cache_redis_url == "redis://cache.test/0"
    assert erp.document_list_cache_namespace == "erp"
    assert mes.oidc_audience == "mes-api" and mes.document_storage_uri_root is None
    assert not mes.document_list_cache_redis_url
    assert Settings().oidc_audience == "test-api"

    del erp_environment["DATABASE_URL"]
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        Settings(environ=erp_environment)


def test_workspace_factory_uses_injected_settings_and_can_leave_logging_to_parent(application_environment, monkeypatch):
    from backend.app import main

    @asynccontextmanager
    async def lifespan(app, *, settings, configure_logging):
        app.state.settings = settings
        assert not configure_logging
        yield

    monkeypatch.setattr(main, "lifespan", lifespan)
    first = Settings(environ={**application_environment, "OIDC_AUDIENCE": "erp-api"})
    second = Settings(environ={**application_environment, "OIDC_AUDIENCE": "mes-api"})
    erp = main.create_app(first, configure_logging=False)
    mes = main.create_app(second, configure_logging=False)

    async def check():
        async with erp.router.lifespan_context(erp), mes.router.lifespan_context(mes):
            assert erp.state.settings is first
            assert mes.state.settings is second

    asyncio.run(check())


def test_retired_connectors_do_not_read_credentials(application_environment):
    settings = Settings(environ={**application_environment, "MANUFACTURING_SOURCES_FILE": "unused",
                                 "MANUFACTURING_EVALUATION_REGISTRY": "unused"})
    assert not hasattr(settings, "manufacturing_sources_file")
    assert not hasattr(settings, "manufacturing_evaluation_registry")


def test_qa_snapshots_can_be_disabled_and_reject_invalid_configuration(application_environment, monkeypatch):
    monkeypatch.setenv("QA_SNAPSHOTS_ENABLED", "false")
    assert Settings().qa_snapshots_enabled is False
    monkeypatch.setenv("QA_SNAPSHOTS_ENABLED", "yes")
    with pytest.raises(RuntimeError, match="QA_SNAPSHOTS_ENABLED"):
        Settings()


def test_memory_switch_is_explicit_and_rejects_invalid_values(application_environment, monkeypatch):
    monkeypatch.delenv('CONVERSATION_MEMORY_ENABLED', raising=False)
    assert not Settings().conversation_memory_enabled
    monkeypatch.setenv('CONVERSATION_MEMORY_ENABLED', 'true')
    assert Settings().conversation_memory_enabled
    monkeypatch.setenv('CONVERSATION_MEMORY_ENABLED', 'false')
    assert not Settings().conversation_memory_enabled
    monkeypatch.setenv('CONVERSATION_MEMORY_ENABLED', 'yes')
    with pytest.raises(RuntimeError, match='CONVERSATION_MEMORY_ENABLED'):
        Settings()


@pytest.mark.parametrize('name,value', [('RAG_RERANK_TOP_K','0'),('RAG_RERANK_TOP_K','25'),
    ('RAG_RERANK_TOP_K','bad'),('RAG_PARENT_CONTEXT_ENABLED','yes')])
def test_parent_configuration_rejects_invalid_values(application_environment,monkeypatch,name,value):
    monkeypatch.setenv(name,value)
    with pytest.raises(RuntimeError):Settings()


def test_parent_configuration_is_explicit_and_reproducible(application_environment,monkeypatch):
    monkeypatch.setenv('RAG_RERANK_TOP_K','12')
    monkeypatch.setenv('RAG_PARENT_CONTEXT_ENABLED','true')
    settings=Settings()
    assert settings.rag_rerank_top_k==12 and settings.rag_parent_context_enabled


@pytest.mark.parametrize("name,value", [
    ("RAG_CONTEXT_SELECTION_ENABLED", "yes"), ("RAG_CONTEXT_SELECTION_OUTPUT_TOKENS", "0"),
    ("RAG_CONTEXT_SELECTION_PROMPT_BYTES", "999999"), ("RAG_CONTEXT_SELECTION_TIMEOUT_SECONDS", "nan"),
])
def test_context_selection_configuration_is_bounded(application_environment, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        Settings()


def test_active_credentials_are_still_required(application_environment, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    with pytest.raises(RuntimeError, match="DASHSCOPE_API_KEY"):
        Settings()


@pytest.mark.parametrize("value", ["0", "-1", "121", "nan", "inf"])
def test_embedding_timeout_is_bounded(application_environment, monkeypatch, value):
    monkeypatch.setenv("EMBEDDING_TIMEOUT_SECONDS", value)
    with pytest.raises(RuntimeError, match="EMBEDDING_TIMEOUT_SECONDS"):
        Settings()


def test_embedding_timeout_defaults_to_thirty_seconds(application_environment, monkeypatch):
    monkeypatch.delenv("EMBEDDING_TIMEOUT_SECONDS", raising=False)
    assert Settings().embedding_timeout_seconds == 30


@pytest.mark.parametrize("name,value", [
    ("MILVUS_URI", "file:///tmp/store"), ("MILVUS_URI", "http://user:secret@host:19530"),
    ("MILVUS_COLLECTION", 'bad"collection'), ("MILVUS_TIMEOUT_SECONDS", "nan"),
    ("MILVUS_TIMEOUT_SECONDS", "0"), ("MILVUS_TIMEOUT_SECONDS", "121"),
])
def test_milvus_configuration_is_validated(application_environment, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        Settings()


def test_milvus_credentials_fail_closed(application_environment, monkeypatch, tmp_path):
    monkeypatch.setenv("MILVUS_TOKEN", "")
    with pytest.raises(RuntimeError, match="缺少 Milvus"):
        Settings()
    monkeypatch.setenv("MILVUS_TOKEN_FILE", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="无法读取"):
        Settings()
    path = tmp_path / "credential"
    path.write_text("secret-without-username", encoding="utf-8")
    monkeypatch.setenv("MILVUS_TOKEN_FILE", str(path))
    with pytest.raises(RuntimeError, match="username:password") as error:
        Settings()
    assert "secret-without-username" not in str(error.value)


def test_milvus_secret_file_and_purpose_override(application_environment, monkeypatch, tmp_path):
    reader = tmp_path / "reader"
    writer = tmp_path / "writer"
    reader.write_text("reader:read-secret\n", encoding="utf-8")
    writer.write_text("writer:write-secret\n", encoding="utf-8")
    monkeypatch.setenv("MILVUS_TOKEN_FILE", str(reader))
    monkeypatch.setenv("MILVUS_WORKER_TOKEN_FILE", str(writer))
    assert Settings().milvus_token == "reader:read-secret"
    assert Settings(milvus_access="write").milvus_token == "writer:write-secret"


@pytest.mark.parametrize('name,value', [
    ('AGENTIC_RAG_MODE','unbounded'), ('AGENT_MAX_DECISIONS','4'), ('AGENT_MAX_SEARCHES','0'),
    ('AGENT_MAX_READS','3'), ('AGENT_MAX_EVIDENCE','1000'), ('AGENT_MAX_PROMPT_BYTES','999999'),
    ('AGENT_MAX_OUTPUT_TOKENS','0'), ('AGENT_MAX_DECISION_TOKENS','1'), ('AGENT_MAX_SECONDS','nan'),
    ('AGENT_DECISION_TIMEOUT_SECONDS','inf'), ('AGENT_MAX_DECISIONS','not-an-int')])
def test_agent_limits_are_validated(application_environment, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        Settings()


@pytest.mark.parametrize("name,value", [
    ("RAG_PLANNER_MODE", "always"), ("RAG_REPAIR_ENABLED", "yes"),
    ("RAG_MAX_OPTIONAL_CALLS", "7"), ("RAG_MAX_OPTIONAL_CALLS", "secret-invalid"),
    ("RAG_MAX_OPTIONAL_TOKENS", "0"), ("RAG_MAX_OPTIONAL_SECONDS", "nan"),
    ("RAG_PLANNER_OUTPUT_TOKENS", "1"), ("RAG_PLANNER_TIMEOUT_SECONDS", "inf"),
    ("RAG_REPAIR_OUTPUT_TOKENS", "9000"), ("RAG_REPAIR_PROMPT_BYTES", "999999"),
    ("RAG_REPAIR_TIMEOUT_SECONDS", "secret-invalid"),
])
def test_rag_routing_limits_are_validated(application_environment, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name) as error:
        Settings()
    assert "secret-invalid" not in str(error.value)


def test_rag_routing_defaults(application_environment):
    settings = Settings()
    assert settings.rag_planner_mode == "auto" and settings.rag_repair_enabled
    assert settings.rag_max_optional_calls == 4 and settings.rag_max_optional_tokens == 32000
    assert settings.rag_feedback_enabled and settings.rag_max_searches == 3
    assert settings.rag_regeneration_output_tokens == 2048 and settings.rag_regeneration_timeout_seconds == 15


@pytest.mark.parametrize('name,value', [('RAG_FEEDBACK_ENABLED','yes'), ('RAG_MAX_SEARCHES','0'),
    ('RAG_MAX_SEARCHES','5'), ('RAG_REGENERATION_OUTPUT_TOKENS','1'), ('RAG_REGENERATION_TIMEOUT_SECONDS','nan')])
def test_feedback_limits_are_validated(application_environment, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        Settings()
