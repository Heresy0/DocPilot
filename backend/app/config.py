"""合同服务和独立任务使用的环境变量及凭据文件读取。"""
import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def required_env(name: str, *, environ: Mapping[str, str] | None = None) -> str:
    environment = os.environ if environ is None else environ
    value = environment.get(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")
    return value


def read_milvus_token_file(filename: str) -> str:
    """Read a native Milvus credential without putting its contents in errors."""
    path = Path(filename)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise RuntimeError("无法读取 MILVUS_TOKEN_FILE 密钥文件") from None
    username, separator, password = token.partition(":")
    if not separator or not username or not password or "\n" in token or "\r" in token:
        raise RuntimeError("MILVUS_TOKEN_FILE 必须包含 username:password")
    return token
