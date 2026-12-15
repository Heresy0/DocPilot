"""Build an isolated queue and contract versions for document processing."""

import hashlib
from uuid import uuid4

import pytest
from langchain_core.documents import Document
from sqlalchemy import create_engine, event

from backend.app.db.contracts import (
    Contract,
    ContractBase,
    ContractOutbox,
    ContractTask,
    ContractVersion,
)
from backend.app.db.models import KnowledgeBase, Tenant
from backend.app.db.session import create_session_factory


@pytest.fixture
def contract_db(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'contracts.sqlite').as_posix()}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    ContractBase.metadata.create_all(engine)
    sessions = create_session_factory(engine)
    yield sessions, seed_contract(sessions), tmp_path
    engine.dispose()


def seed_contract(sessions):
    with sessions.begin() as session:
        tenant = Tenant(name="合同测试租户")
        session.add(tenant)
        session.flush()
        library = KnowledgeBase(tenant_id=tenant.id, name="合同库")
        session.add(library)
        session.flush()
        contract = Contract(
            tenant_id=tenant.id, knowledge_base_id=library.id,
            number="V1-TEST", title="采购合同", kind="采购",
        )
        session.add(contract)
        session.flush()
        return contract.id


def queue_version(contract_db, number, *, attempt_limit=3, payload=None):
    sessions, contract_id, directory = contract_db
    if payload is None:
        payload = f"synthetic version {number}".encode()
    key = f"{uuid4().hex}.pdf"
    (directory / key).write_bytes(payload)
    with sessions.begin() as session:
        contract = session.get(Contract, contract_id)
        contract.latest_version_no = max(number, contract.latest_version_no)
        version = ContractVersion(
            contract_id=contract.id, tenant_id=contract.tenant_id,
            knowledge_base_id=contract.knowledge_base_id, number=number,
            filename="sample.pdf", object_key=key, size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        session.add(version)
        session.flush()
        task = ContractTask(version_id=version.id, attempt_limit=attempt_limit)
        session.add(task)
        session.flush()
        session.add(ContractOutbox(task_id=task.id))
        return task.id, version.id


def example_parse(_path):
    return [Document(page_content="付款：验收后 30 日内结清。", metadata={"page": 2})]
