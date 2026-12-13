"""Explicit ownership of knowledge-base tasks in a shared worker database."""

from copy import copy
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import true, tuple_
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from .config import Settings, read_milvus_token_file


@dataclass(frozen=True, slots=True)
class WorkerRoute:
    name: str
    settings: Settings
    scopes: frozenset[tuple[UUID, UUID]] | None
    write_scopes: frozenset[tuple[UUID, UUID]] | None = None
    queue_schema: str | None = None


class _InvalidRoute(ValueError):
    pass


def worker_scope_filter(model, scopes):
    if scopes is None:
        return true()
    return tuple_(model.tenant_id, model.knowledge_base_id).in_(sorted(scopes))


def _required_string(values, key):
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _InvalidRoute(f"{key} 必须为非空字符串")
    return value.strip()


def _path(values, key, parent):
    path = Path(_required_string(values, key)).expanduser()
    return (parent / path).resolve()


def _scope_list(values, key, *, required=False):
    raw_scopes = values.get(key, [])
    if not isinstance(raw_scopes, list) or (required and not raw_scopes):
        raise _InvalidRoute(f"{key} 必须为有效知识库列表")
    scopes = set()
    for scope in raw_scopes:
        if not isinstance(scope, dict) or set(scope) != {"tenant_id", "knowledge_base_id"}:
            raise _InvalidRoute(f"{key} 必须包含 tenant_id 和 knowledge_base_id")
        try:
            pair = (UUID(_required_string(scope, "tenant_id")), UUID(_required_string(scope, "knowledge_base_id")))
        except ValueError:
            raise _InvalidRoute(f"{key} 的租户和知识库必须是有效 UUID") from None
        if pair in scopes:
            raise _InvalidRoute(f"{key} 包含重复知识库")
        scopes.add(pair)
    return frozenset(scopes)


def _milvus_resource(values):
    uri = _required_string(values, "milvus_uri").rstrip("/")
    parsed = urlsplit(uri)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment):
        raise _InvalidRoute("milvus_uri 必须为有效的 HTTP(S) 地址")
    collection = _required_string(values, "milvus_collection")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", collection):
        raise _InvalidRoute("milvus_collection 必须为有效的集合名")
    host = parsed.hostname.rstrip(".")
    if not host:
        raise _InvalidRoute("milvus_uri 必须为有效的 HTTP(S) 地址")
    netloc = f"[{host}]" if ":" in host else host
    port = parsed.port
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        netloc += f":{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", "")), collection


def _database_url(base, values, config_dir, *, explicit=False):
    if "database_url_file" not in values:
        if explicit:
            raise _InvalidRoute("Go 接管向量同步时，每条可写路由必须配置 database_url_file")
        return base.database_url
    try:
        dsn = _path(values, "database_url_file", config_dir).read_text(encoding="utf-8").strip()
        if not dsn or any(char in dsn for char in "\r\n\x00"):
            raise ValueError()
        url = make_url(dsn)
    except (OSError, ValueError, ArgumentError):
        raise _InvalidRoute("无法读取有效的 database_url_file") from None
    if explicit:
        # SQLAlchemy/psycopg and pgx handle host overrides and repeated URL keys differently.
        identity_keys = {"host", "hostaddr", "port", "user", "password", "dbname", "database", "service", "servicefile", "search_path"}
        query_keys = {key.lower() for key in url.query}
        if (url.drivername not in {"postgresql", "postgresql+psycopg"} or not url.host or "," in url.host
                or not url.database or query_keys & identity_keys or len(query_keys) != len(url.query)
                or any(len(entries) != 1 for entries in url.normalized_query.values())):
            raise _InvalidRoute("database_url_file 必须为单主机 PostgreSQL URL，schema 应在 options 中设置")
    return dsn


def _queue_resources(database_url):
    url = make_url(database_url)
    if url.get_backend_name() not in {"postgresql", "postgres"}:
        return ((database_url,),), None
    # 登录角色不会改变已明确指定 schema 的任务表归属。
    query = url.normalized_query
    options = query.get("options", ("",))[-1]
    declared = set(re.findall(r"(?:^|\s)(?:-c\s*|--)search_path=(\S+)", options))
    declared.update(filter(None, query.get("search_path", ())))
    search_path = next(iter(declared)) if len(declared) == 1 else ""
    schema = search_path.split(",", 1)[0].strip().lower()
    if (not re.fullmatch(r"[a-z_][a-z_0-9$]*", schema)
            or schema in {"pg_catalog", "pg_temp"}):
        schema = None
    hosts = [host for entry in query.get("host", (url.host or "",)) for host in entry.split(",")]
    ports = [port for entry in query.get("port", (str(url.port or 5432),)) for port in entry.split(",")]
    endpoints = []
    for index, host in enumerate(hosts):
        port = ports[min(index, len(ports) - 1)] or "5432"
        if host.count(":") == 1 or host.startswith("["):
            parsed = urlsplit("//" + host)
            host, port = parsed.hostname or "", str(parsed.port or port)
        endpoints.append((host.lower().rstrip("."), port, url.database))
    return endpoints, schema


def _route_settings(base, values, config_dir, access, resource, database_url):
    settings = copy(base)
    settings.database_url = database_url
    token_key = "milvus_worker_token_file" if access == "write" and "milvus_worker_token_file" in values else "milvus_token_file"
    settings.milvus_uri, settings.milvus_collection = resource
    try:
        settings.milvus_token = read_milvus_token_file(str(_path(values, token_key, config_dir)))
    except RuntimeError:
        raise _InvalidRoute(f"无法读取有效的 {token_key}") from None
    settings.document_storage_dir = _path(values, "document_storage_dir", config_dir)
    source = Path(values.get("source_document_storage_dir", base.document_storage_dir))
    if not source.is_absolute():
        raise _InvalidRoute("source_document_storage_dir 必须是 API 的绝对原件路径")
    settings.source_document_storage_dir = source
    return settings


def load_worker_routes(settings, *, milvus_access="read", require_database_url_file=False):
    filename = os.getenv("WORKER_ROUTES_FILE", "").strip()
    if not filename:
        return (WorkerRoute("default", settings, None),)
    config = Path(filename).expanduser().resolve()
    try:
        payload = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise RuntimeError("无法读取 WORKER_ROUTES_FILE") from None
    if not isinstance(payload, dict) or set(payload) != {"routes"} or not isinstance(payload["routes"], list) or not payload["routes"]:
        raise RuntimeError("WORKER_ROUTES_FILE 必须设置至少一条 routes 路由")

    permitted_keys = {
        "name", "scopes", "quality_scopes", "milvus_uri", "milvus_collection", "milvus_token_file", "milvus_worker_token_file",
        "document_storage_dir", "source_document_storage_dir",
        "database_url_file", "index_enabled",
    }
    routes, names, owned_resources, owned_queues = [], set(), set(), {}
    for number, values in enumerate(payload["routes"], 1):
        try:
            if not isinstance(values, dict) or set(values) - permitted_keys:
                raise _InvalidRoute("包含未知路由字段")
            name = _required_string(values, "name")
            if name in names or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
                raise _InvalidRoute("路由名称必须有效且唯一")
            scopes = _scope_list(values, "scopes", required=True)
            extra = _scope_list(values, "quality_scopes")
            if scopes & extra:
                raise _InvalidRoute("quality_scopes 只声明额外的只读知识库")
            writable = values.get("index_enabled", True)
            if not isinstance(writable, bool):
                raise _InvalidRoute("index_enabled 必须为布尔值")
            resource = _milvus_resource(values)
            writing = {(resource, scope) for scope in scopes} if writable else set()
            if writing & owned_resources:
                raise _InvalidRoute("同一个 Milvus 集合中的知识库只能由一条索引路由处理")
            queue_scopes, schema = set(), None
            if milvus_access == "write" and not writable:
                route = None
            else:
                database_url = _database_url(settings, values, config.parent,
                                             explicit=require_database_url_file and writable)
                if writable:
                    endpoints, schema = _queue_resources(database_url)
                    queue_scopes = {(endpoint, scope) for endpoint in endpoints for scope in scopes}
                    for queue_scope in queue_scopes:
                        existing = owned_queues.get(queue_scope, set())
                        if existing and (schema is None or None in existing or schema in existing):
                            raise _InvalidRoute("同一个数据库队列中的知识库只能由一条索引路由处理")
                route_settings = _route_settings(settings, values, config.parent, milvus_access, resource, database_url)
                route = WorkerRoute(name, route_settings, scopes,
                                    write_scopes=scopes if writable else frozenset(), queue_schema=schema)
        except (TypeError, ValueError, OSError, RuntimeError, ArgumentError) as exc:
            reason = str(exc) if isinstance(exc, _InvalidRoute) else "路由字段值无效"
            raise RuntimeError(f"WORKER_ROUTES_FILE 第 {number} 条路由无效。{reason}") from None
        names.add(name)
        owned_resources.update(writing)
        for queue_scope in queue_scopes:
            owned_queues.setdefault(queue_scope, set()).add(schema)
        routes.append((name, route, resource, extra))
    result = []
    for name, route, resource, extra in routes:
        if any((resource, scope) not in owned_resources for scope in extra):
            raise RuntimeError(f"路由 {name} 的 quality_scopes 必须由同一个 Milvus 集合中的路由维护")
        if route is not None:
            result.append(replace(route, scopes=route.scopes | extra) if milvus_access == "read" else route)
    if not result:
        raise RuntimeError("WORKER_ROUTES_FILE 没有启用任何索引路由")
    return tuple(result)
