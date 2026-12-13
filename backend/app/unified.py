"""Serve the three existing workspace applications on a single ASGI listener."""

import os
import re
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.routing import Mount, Route

from .config import Settings
from .main import configure_application_logging, create_app


WORKSPACES = (('erp', '/erp'), ('mes', '/mes'), ('knowledge', ''))
_ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_RUNTIME_KEYS = (
    'DOCUMENT_STORAGE_DIR', 'DOCUMENT_STORAGE_URI_ROOT', 'MILVUS_TOKEN_FILE',
    'MILVUS_WORKER_TOKEN_FILE', 'MILVUS_TOKEN', 'MANUFACTURING_SOURCES_FILE',
    'MANUFACTURING_EVALUATION_REGISTRY', 'MANUFACTURING_SHARED_LIBRARY_SOURCE_STORAGE_DIR',
)


def _read_raw_env(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except (OSError, UnicodeError):
        raise RuntimeError(f'无法读取工作区环境文件 {path.name}。') from None
    values = {}
    for line_number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        key = key.strip()
        if not separator or _ENV_NAME.fullmatch(key) is None:
            raise RuntimeError(f'工作区环境文件 {path.name} 第 {line_number} 行须使用 KEY=VALUE。')
        values[key] = value
    return values


def _workspace_environment(workspace: str, environ: Mapping[str, str]) -> dict[str, str]:
    prefix = f'UNIFIED_{workspace.upper()}_'
    env_file = environ.get(f'{prefix}ENV_FILE', '').strip()
    if not env_file:
        raise RuntimeError(f'缺少环境变量 {prefix}ENV_FILE。')
    workspace_values = _read_raw_env(Path(env_file))
    for key in ('DATABASE_URL', 'REDIS_URL'):
        if not workspace_values.get(key, '').strip():
            raise RuntimeError(f'工作区 {workspace} 的环境文件必须配置 {key}。')
    values = {**environ, **workspace_values}
    for key in _RUNTIME_KEYS:
        override = prefix + key
        if override in environ:
            values[key] = environ[override]
    if workspace != 'erp':
        values.pop('MANUFACTURING_SHARED_LIBRARY_PUBLISHER_KB_IDS', None)
    values['UNIFIED_WORKSPACE_NAVIGATION'] = 'true'
    return values


async def _workspace_slash(request: Request) -> RedirectResponse:
    target = request.url.path + '/'
    if request.url.query:
        target += '?' + request.url.query
    return RedirectResponse(target, status_code=308)


def create_unified_app(
    workspace_apps: Mapping[str, FastAPI] | None = None,
    *, environ: Mapping[str, str] | None = None,
) -> Starlette:
    @asynccontextmanager
    async def lifespan(unified: Starlette):
        process_env = os.environ if environ is None else environ
        if workspace_apps is None:
            configure_application_logging(process_env.get('LOG_LEVEL', 'INFO').strip().upper() or 'INFO')
            settings = {name: Settings(environ=_workspace_environment(name, process_env)) for name, _ in WORKSPACES}
            # 单 API 的 MES 从 ERP 订阅共享库，复用同一批 UUID 确定 ERP 发布范围。
            settings['erp'].manufacturing_publisher_kb_ids |= settings['mes'].shared_manufacturing_kb_ids
            applications = {
                name: create_app(workspace_settings, configure_logging=False)
                for name, workspace_settings in settings.items()
            }
        else:
            applications = workspace_apps
        # Starlette mounts set root_path for the existing frontend and authentication routes.
        unified.router.routes[:] = [Route(path, _workspace_slash) for _, path in WORKSPACES if path] + [
            Mount(path or '/', app=applications[name], name=name) for name, path in WORKSPACES
        ]
        async with AsyncExitStack() as stack:
            # Mounted applications do not receive lifespan events automatically.
            for name, _ in WORKSPACES:
                workspace = applications[name]
                await stack.enter_async_context(workspace.router.lifespan_context(workspace))
            yield

    return Starlette(lifespan=lifespan)


app = create_unified_app()
