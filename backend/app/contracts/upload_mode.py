"""Single upload writer shared by the legacy API and the Go service."""

import os

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


def writer_mode(database, *, lock=False):
    if database.get_bind().dialect.name != "postgresql":
        return "legacy"
    try:
        if os.getenv("CONTRACT_UPLOAD_MANAGED") != "1" and not database.scalar(
            text("SELECT to_regprocedure('uploads.writer_mode(boolean)') IS NOT NULL")
        ):
            return "legacy"
        return database.scalar(
            text("SELECT uploads.writer_mode(:lock)"), {"lock": lock}
        )
    except SQLAlchemyError as exc:
        raise HTTPException(503, "上传入口暂不可核实。") from exc


def require_legacy_writer(database):
    if writer_mode(database, lock=True) != "legacy":
        raise HTTPException(409, "此上传入口已停用，请核对原操作并刷新页面。")
