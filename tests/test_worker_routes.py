import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.worker_routes import load_worker_routes


def _route(tmp_path, name, scope, *, collection="manufacturing_chunks", quality_scopes=()):
    (tmp_path / f"{name}-read.token").write_text(f"{name}:read", encoding="utf-8")
    (tmp_path / f"{name}-write.token").write_text(f"{name}:write", encoding="utf-8")
    encode = lambda pair: dict(tenant_id=str(pair[0]), knowledge_base_id=str(pair[1]))
    return dict(
        name=name, scopes=[encode(scope)], quality_scopes=[encode(pair) for pair in quality_scopes],
        milvus_uri="http://milvus:19530/", milvus_collection=collection,
        milvus_token_file=f"{name}-read.token", milvus_worker_token_file=f"{name}-write.token",
        document_storage_dir=f"{name}-documents", source_document_storage_dir=str(tmp_path / "api-documents"),
    )


def _settings(tmp_path, monkeypatch, routes):
    path = tmp_path / "worker-routes.json"
    path.write_text(json.dumps({"routes": routes}), encoding="utf-8")
    monkeypatch.setenv("WORKER_ROUTES_FILE", str(path))
    return SimpleNamespace(database_url="postgresql://same-database", milvus_token="base:token",
                           document_storage_dir=tmp_path / "api-documents")


def test_worker_routes_keep_write_ownership_and_allow_explicit_shared_quality_read(tmp_path, monkeypatch):
    tenant, shared, mes_private = uuid4(), uuid4(), uuid4()
    erp_scope, mes_scope = (tenant, shared), (tenant, mes_private)
    base = _settings(tmp_path, monkeypatch, [
        _route(tmp_path, "erp", erp_scope),
        _route(tmp_path, "mes", mes_scope, quality_scopes=[erp_scope]),
    ])
    writers = load_worker_routes(base, milvus_access="write")
    readers = load_worker_routes(base)
    assert [r.scopes for r in writers] == [{erp_scope}, {mes_scope}]
    assert [r.scopes for r in readers] == [{erp_scope}, {mes_scope, erp_scope}]
    assert readers[1].write_scopes == {mes_scope}
    assert writers[1].settings.milvus_token == "mes:write"
    assert readers[1].settings.milvus_token == "mes:read"
    assert writers[1].settings.document_storage_dir == tmp_path / "mes-documents"
    assert writers[1].settings.source_document_storage_dir == tmp_path / "api-documents"
    assert writers[1].settings.database_url == base.database_url
    assert base.milvus_token == "base:token"


@pytest.mark.parametrize("bad_route", ["duplicated_writer", "unknown_reader", "other_collection"])
def test_worker_routes_fail_closed_on_overlapping_writes_or_unowned_quality_scopes(tmp_path, monkeypatch, bad_route):
    tenant = uuid4()
    erp_scope, mes_scope = (tenant, uuid4()), (tenant, uuid4())
    if bad_route == "duplicated_writer":
        other = _route(tmp_path, "mes", erp_scope)
    elif bad_route == "unknown_reader":
        other = _route(tmp_path, "mes", mes_scope, quality_scopes=[(tenant, uuid4())])
    else:
        other = _route(tmp_path, "mes", mes_scope, collection="another_collection", quality_scopes=[erp_scope])
    base = _settings(tmp_path, monkeypatch, [_route(tmp_path, "erp", erp_scope), other])
    with pytest.raises(RuntimeError, match="只能由一条索引路由|同一个 Milvus 集合"):
        load_worker_routes(base, milvus_access="write")


def test_worker_routes_keep_legacy_runtime_when_manifest_is_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKER_ROUTES_FILE", raising=False)
    base = SimpleNamespace(document_storage_dir=tmp_path)
    route, = load_worker_routes(base, milvus_access="write")
    assert route.settings is base and route.scopes is None
    handoff, = load_worker_routes(base, milvus_access="write", require_database_url_file=True)
    assert handoff == route


def test_read_only_route_can_use_separate_database_for_an_existing_scope(tmp_path, monkeypatch):
    scope = (uuid4(), uuid4())
    dsn = "postgresql+psycopg://fixture@db/shared?options=-csearch_path%3Dworkspace_mes"
    (tmp_path / "mes.dsn").write_text(dsn, encoding="utf-8")
    primary = _route(tmp_path, "erp", scope)
    read_only = _route(tmp_path, "mes", scope)
    read_only.update(database_url_file="mes.dsn", index_enabled=False)
    (tmp_path / "mes-write.token").unlink()
    base = _settings(tmp_path, monkeypatch, [primary, read_only])
    writer, = load_worker_routes(base, milvus_access="write")
    _, reader = load_worker_routes(base)
    assert writer.name == "erp"
    assert reader.scopes == {scope} and reader.write_scopes == set()
    assert reader.settings.database_url == dsn and reader.settings.milvus_token == "mes:read"


def test_same_scope_in_physically_separate_collections_can_have_two_writers(tmp_path, monkeypatch):
    scope = (uuid4(), uuid4())
    dsn = "postgresql+psycopg://fixture@db/shared?options=-csearch_path%3Dworkspace_mes"
    (tmp_path / "mes.dsn").write_text(dsn, encoding="utf-8")
    second = _route(tmp_path, "mes", scope, collection="mes_chunks")
    second["database_url_file"] = "mes.dsn"
    base = _settings(tmp_path, monkeypatch, [_route(tmp_path, "erp", scope), second])
    erp, mes = load_worker_routes(base, milvus_access="write")
    assert erp.scopes == mes.scopes == {scope}
    assert (erp.settings.database_url, mes.settings.database_url) == (base.database_url, dsn)


def test_routed_handoff_requires_database_file_for_writers_only(tmp_path, monkeypatch):
    scope = (uuid4(), uuid4())
    erp = _route(tmp_path, "erp", scope)
    mes = _route(tmp_path, "mes", scope)
    mes["index_enabled"] = False
    (tmp_path / "mes-write.token").unlink()
    base = _settings(tmp_path, monkeypatch, [erp, mes])
    with pytest.raises(RuntimeError, match="必须配置 database_url_file"):
        load_worker_routes(base, milvus_access="write", require_database_url_file=True)

    erp["database_url_file"] = "erp.dsn"
    (tmp_path / "erp.dsn").write_text("postgresql+psycopg://fixture@db/erp\n", encoding="utf-8")
    base = _settings(tmp_path, monkeypatch, [erp, mes])
    route, = load_worker_routes(base, milvus_access="write", require_database_url_file=True)
    assert route.name == "erp"
    assert route.settings.database_url == "postgresql+psycopg://fixture@db/erp"
    assert route.settings.milvus_token == "erp:write"


@pytest.mark.parametrize("query", [
    "host=db-a:5432&host=db-b:5433",
    "host=db-a",
    "search_path=workspace_erp",
    "sslmode=require&sslmode=disable",
    "sslmode=require&SSLMODE=disable",
])
def test_routed_handoff_rejects_database_urls_parsed_differently_by_the_workers(tmp_path, monkeypatch, query):
    erp = _route(tmp_path, "erp", (uuid4(), uuid4()))
    erp["database_url_file"] = "erp.dsn"
    (tmp_path / "erp.dsn").write_text(f"postgresql+psycopg://fixture:secret@db/platform?{query}", encoding="utf-8")
    base = _settings(tmp_path, monkeypatch, [erp])
    with pytest.raises(RuntimeError, match="必须为单主机 PostgreSQL URL") as error:
        load_worker_routes(base, milvus_access="write", require_database_url_file=True)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(("second_query", "conflicts"), [
    ("options=-csearch_path%3Derp%2Cpublic&sslmode=require", True),
    ("options=--search_path%3Derp", True),
    ("sslmode=require", True),
    ("options=-csearch_path%3D%24user%2Cpublic", True),
    ("options=-csearch_path%3Dmes%2Cpublic", False),
])
def test_queue_scope_uses_declared_schema_and_ignores_roles_and_collection(tmp_path, monkeypatch, second_query, conflicts):
    scope = (uuid4(), uuid4())
    erp = _route(tmp_path, "erp", scope, collection="erp_chunks")
    mes = _route(tmp_path, "mes", scope, collection="mes_chunks")
    for route, dsn in ((erp, "postgresql+psycopg://publisher:fake@DB:5432/main?options=-csearch_path%3Derp"),
                       (mes, f"postgresql://reader:fake@db/main?{second_query}")):
        route["database_url_file"] = f"{route['name']}.dsn"
        (tmp_path / route["database_url_file"]).write_text(dsn, encoding="utf-8")
    base = _settings(tmp_path, monkeypatch, [erp, mes])
    if conflicts:
        with pytest.raises(RuntimeError, match="同一个数据库队列") as error:
            load_worker_routes(base, milvus_access="write", require_database_url_file=True)
        assert ":fake@" not in str(error.value)
    else:
        routes = load_worker_routes(base, milvus_access="write", require_database_url_file=True)
        assert [route.name for route in routes] == ["erp", "mes"]
        assert [route.queue_schema for route in routes] == ["erp", "mes"]


def test_milvus_dns_aliases_in_uri_spelling_cannot_duplicate_ownership(tmp_path, monkeypatch):
    scope = (uuid4(), uuid4())
    erp = _route(tmp_path, "erp", scope)
    mes = _route(tmp_path, "mes", scope)
    erp["milvus_uri"] = "http://Milvus./"
    mes["milvus_uri"] = "http://milvus:80"
    base = _settings(tmp_path, monkeypatch, [erp, mes])
    with pytest.raises(RuntimeError, match="同一个 Milvus 集合"):
        load_worker_routes(base, milvus_access="write")
