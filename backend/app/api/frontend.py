"""合同工作台的同源登录配置，只向浏览器返回公开字段。"""
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def _issuer_origin(issuer: str) -> str:
    parts = urlsplit(issuer)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username
        or parts.password
        or any(char in parts.netloc for char in "'\"; ")
    ):
        raise HTTPException(503, "登录服务地址配置无效。")
    return f"{parts.scheme}://{parts.netloc}"


def browser_settings(request: Request) -> dict:
    """返回工作台的登录地址、客户端标识与上传限制。"""
    settings = request.app.state.settings
    _issuer_origin(settings.oidc_issuer)
    return {
        "issuer": settings.oidc_issuer,
        "client_id": settings.oidc_frontend_client_id,
        "max_upload_bytes": settings.max_upload_bytes,
        "base_path": request.scope.get("root_path", ""),
        "workspaces": [],
    }
