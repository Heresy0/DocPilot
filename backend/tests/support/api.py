"""Synthetic users, contracts and an in-process HTTP client."""

import json
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import ContractSettings
from backend.app.db.contracts import ContractBase
from backend.app.db.models import KnowledgeBase, KnowledgeBaseUserGrant, Tenant, User
from backend.app.db.session import create_session_factory
from backend.app.main import create_app
from backend.app.security.oidc import OidcClaims, TokenVerificationError
from backend.app.workers.worker import DocumentWorker


def auth(subject="editor"):
    return {"Authorization": f"Bearer {subject}"}


class StubTokenVerifier:
    def verify(self, token):
        if token not in {"editor", "viewer", "outsider"}:
            raise TokenVerificationError("测试令牌无效")
        return OidcClaims(subject=token)


@dataclass
class ContractWorkspace:
    client: TestClient
    sessions: sessionmaker[Session]
    storage: Path
    library: UUID
    foreign_library: UUID
    tenant: UUID
    viewer: UUID


@pytest.fixture
def workspace(tmp_path):
    url = f"sqlite:///{(tmp_path / 'metadata.sqlite').as_posix()}"
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    ContractBase.metadata.create_all(engine)
    sessions = create_session_factory(engine)
    with sessions.begin() as session:
        home, foreign = Tenant(name="合同租户"), Tenant(name="其他租户")
        session.add_all([home, foreign])
        session.flush()
        library = KnowledgeBase(tenant_id=home.id, name="本租户合同库", visibility="restricted")
        foreign_library = KnowledgeBase(tenant_id=foreign.id, name="外租户合同库", visibility="restricted")
        editor = User(tenant_id=home.id, external_subject="editor", name="合同编辑者")
        viewer = User(tenant_id=home.id, external_subject="viewer", name="合同查阅者")
        outsider = User(tenant_id=foreign.id, external_subject="outsider", name="外租户用户")
        session.add_all([library, foreign_library, editor, viewer, outsider])
        session.flush()
        session.add_all([
            KnowledgeBaseUserGrant(tenant_id=user.tenant_id, knowledge_base_id=scope.id, user_id=user.id,
                                   permission=permission)
            for user, scope, permission in [(editor, library, "editor"), (viewer, library, "viewer"),
                                            (outsider, foreign_library, "editor")]
        ])
    storage = tmp_path / "managed"
    config = ContractSettings(url, storage, "https://issuer.example/realms/contracts",
                              "https://issuer.example/certs", "contracts", "contract-workspace")
    app = create_app(config, session_factory=sessions, token_verifier=StubTokenVerifier())
    try:
        with TestClient(app) as client:
            yield ContractWorkspace(client, sessions, storage, library.id, foreign_library.id, home.id, viewer.id)
    finally:
        engine.dispose()


def make_pdf(*pages):
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/Fi"): font,
        })})
        content = DecodedStreamObject()
        content.set_data(f"BT /Fi 14 Tf 60 700 Td ({text}) Tj ET".encode("ascii"))
        page.replace_contents(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def create_record(workspace, number, *, subject="editor", library=None):
    response = workspace.client.post("/api/contracts", headers=auth(subject), json={
        "library_id": str(library or workspace.library), "number": number,
        "title": f"合成合同 {number}", "kind": "procurement",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload(workspace, record, payload, fields=None, filename="contract.pdf", *, subject="editor"):
    response = workspace.client.post(
        f"/api/contracts/{record}/versions", headers=auth(subject),
        files={"file": (filename, payload, "application/pdf")},
        data={"fields": json.dumps(fields or {}, ensure_ascii=False)},
    )
    assert response.status_code == 202, response.text
    return response.json()


def run_job(workspace, version, **kwargs):
    return DocumentWorker(workspace.sessions, workspace.storage, **kwargs).run(UUID(version["task"]["id"]))


def file_url(record, version):
    return f"/api/contracts/{record}/versions/{version['id']}/file"
