import os
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url

from .environment import PROJECT_ROOT, model_api_key, required_env


def database_url() -> str:
    value = required_env("CONTRACT_DATABASE_URL")
    url = make_url(value)
    if url.get_backend_name() != "postgresql" or not url.database or url.database in {"postgres", "template0", "template1"}:
        raise RuntimeError("合同应用需要独立的 PostgreSQL 数据库。")
    other = os.getenv("DATABASE_URL")
    if other:
        current = make_url(other)
        if (url.host, url.port or 5432, url.database) == (current.host, current.port or 5432, current.database):
            raise RuntimeError("合同数据库必须与现有知识库分离。")
    return value


def storage_root() -> Path:
    path = Path(required_env("CONTRACT_STORAGE_ROOT")).resolve()
    legacy = (PROJECT_ROOT / "data" / "documents").resolve()
    if path == path.parent or path.is_relative_to(legacy) or legacy.is_relative_to(path):
        raise RuntimeError("合同应用需要独立的受管文件目录。")
    return path


def rerank_options():
    endpoint = os.getenv("CONTRACT_RERANK_URL", "").strip()
    if not endpoint:
        return None
    return {"endpoint": endpoint, "api_key": model_api_key("CONTRACT_RERANK_API_KEY"),
            "model": os.getenv("CONTRACT_RERANK_MODEL", "qwen3-rerank").strip() or "qwen3-rerank",
            "timeout_seconds": 2.0}


@dataclass(frozen=True)
class ContractSettings:
    database_url: str
    storage_root: Path
    oidc_issuer: str
    oidc_jwks_url: str
    oidc_audience: str
    oidc_frontend_client_id: str
    redis_url: str = ""
    max_upload_bytes: int = 20 * 1024 * 1024

    @classmethod
    def from_environment(cls):
        limit = int(os.getenv("CONTRACT_MAX_UPLOAD_BYTES", str(20 * 1024 * 1024)))
        if not 1024 <= limit <= 50 * 1024 * 1024:
            raise RuntimeError("CONTRACT_MAX_UPLOAD_BYTES 超出支持范围。")
        return cls(database_url(), storage_root(), required_env("CONTRACT_OIDC_ISSUER"),
                   required_env("CONTRACT_OIDC_JWKS_URL"), required_env("CONTRACT_OIDC_AUDIENCE"),
                   required_env("CONTRACT_OIDC_FRONTEND_CLIENT_ID"),
                   os.getenv("CONTRACT_REDIS_URL", "").strip(), limit)
