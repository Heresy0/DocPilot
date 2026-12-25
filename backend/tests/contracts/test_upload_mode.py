"""A failed writer check must not implicitly enable the old upload path."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.frontend import browser_settings
from backend.app.contracts.upload_mode import require_legacy_writer, writer_mode


def postgres():
    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"
    return session


@pytest.mark.parametrize("mode", ["go", "async", "paused", None])
def test_legacy_rejected_even_when_called_directly(monkeypatch, mode):
    monkeypatch.setenv("CONTRACT_UPLOAD_MANAGED", "1")
    db = postgres()
    db.scalar.return_value = mode
    with pytest.raises(HTTPException) as exc:
        require_legacy_writer(db)
    assert exc.value.status_code == 409
    assert db.scalar.call_args.args[1] == {"lock": True}


def test_legacy_uses_the_upload_transaction_after_rollback(monkeypatch):
    monkeypatch.delenv("CONTRACT_UPLOAD_MANAGED", raising=False)
    db = postgres()
    db.scalar.side_effect = [True, "legacy"]
    require_legacy_writer(db)
    assert db.scalar.call_args.args[1] == {"lock": True}
    db.commit.assert_not_called()


def test_managed_schema_unavailable_stops_writes(monkeypatch):
    monkeypatch.setenv("CONTRACT_UPLOAD_MANAGED", "1")
    db = postgres()
    db.scalar.side_effect = SQLAlchemyError("test-only private detail")
    with pytest.raises(HTTPException) as exc:
        require_legacy_writer(db)
    assert exc.value.status_code == 503
    assert "private" not in exc.value.detail


def test_unmigrated_contract_database_uses_the_original_writer(monkeypatch):
    monkeypatch.delenv("CONTRACT_UPLOAD_MANAGED", raising=False)
    db = postgres()
    db.scalar.return_value = False
    assert writer_mode(db) == "legacy"
    assert db.scalar.call_count == 1


def test_login_config_still_available_without_a_verified_writer(monkeypatch):
    monkeypatch.setenv("CONTRACT_UPLOAD_MANAGED", "1")
    monkeypatch.setenv("UPLOAD_SINGLE", "1")
    monkeypatch.setenv("UPLOAD_BATCH", "1")
    db = postgres()
    db.scalar.side_effect = SQLAlchemyError("unavailable")
    settings = SimpleNamespace(
        oidc_issuer="https://example.test/realm",
        oidc_frontend_client_id="contracts",
        max_upload_bytes=1024,
    )
    state = SimpleNamespace(
        settings=settings, database_session_factory=lambda: nullcontext(db)
    )
    request = Request({"type": "http", "app": SimpleNamespace(state=state)})
    config = browser_settings(request)
    assert (
        config["issuer"] == settings.oidc_issuer and config["client_id"] == "contracts"
    )
    assert (
        config["upload_paused"]
        and not config["upload_service"]
        and not config["batch_import"]
    )
    with pytest.raises(HTTPException) as exc:
        require_legacy_writer(db)
    assert exc.value.status_code == 503
