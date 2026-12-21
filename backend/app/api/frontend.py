"""合同工作台的同源登录配置，只向浏览器返回公开字段。"""

import os
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from ..contracts.upload_mode import writer_mode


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
    mode = "legacy"
    if factory := getattr(request.app.state, "database_session_factory", None):
        try:
            with factory() as database:
                mode = writer_mode(database)
        except (SQLAlchemyError, HTTPException):
            # The public login configuration must remain available even if
            # the writer cannot be verified. Neither upload path is offered.
            mode = "paused"
    return {
        "issuer": settings.oidc_issuer,
        "client_id": settings.oidc_frontend_client_id,
        "max_upload_bytes": settings.max_upload_bytes,
        "base_path": request.scope.get("root_path", ""),
        "workspaces": [],
        "upload_paused": mode != "legacy"
        and (mode not in ("go", "async") or os.getenv("UPLOAD_SINGLE") != "1"),
        "batch_import": mode in ("go", "async") and os.getenv("UPLOAD_BATCH") == "1",
        "upload_service": mode in ("go", "async") and os.getenv("UPLOAD_SINGLE") == "1",
    }
