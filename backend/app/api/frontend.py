"""Browser configuration shared by same-origin OIDC clients."""
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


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


def frontend_config(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    _issuer_origin(settings.oidc_issuer)
    return JSONResponse(
        {
            "issuer": settings.oidc_issuer,
            "client_id": settings.oidc_frontend_client_id,
            "max_upload_bytes": settings.max_upload_bytes,
            "base_path": request.scope.get("root_path", ""),
            "workspaces": [],
        },
        headers={"Cache-Control": "no-store"},
    )
