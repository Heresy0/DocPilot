from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..db.models import (
    Department,
    DepartmentMembership,
    KnowledgeBase,
    KnowledgeBaseDepartmentGrant,
    KnowledgeBaseUserGrant,
    Tenant,
    User,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


class ContractBase(DeclarativeBase):
    pass


# The contract deployment needs the existing identity and library ACL tables only.
for access_model in (Tenant, User, Department, DepartmentMembership, KnowledgeBase,
                     KnowledgeBaseDepartmentGrant, KnowledgeBaseUserGrant):
    cast(Table, access_model.__table__).to_metadata(ContractBase.metadata)


class Contract(ContractBase):
    __tablename__ = "contracts"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "knowledge_base_id"],
                             ["knowledge_bases.tenant_id", "knowledge_bases.id"]),
        ForeignKeyConstraint(["tenant_id", "knowledge_base_id", "id", "current_version_id"],
                             ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
                              "contract_versions.contract_id", "contract_versions.id"],
                             name="fk_contract_current_version", use_alter=True),
        UniqueConstraint("tenant_id", "knowledge_base_id", "id"),
        UniqueConstraint("tenant_id", "number"),
        Index("ix_contracts_tenant_library", "tenant_id", "knowledge_base_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    knowledge_base_id: Mapped[UUID] = mapped_column(Uuid)
    number: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(60))
    current_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    current_version_no: Mapped[int] = mapped_column(default=0)
    latest_version_no: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractVersion(ContractBase):
    __tablename__ = "contract_versions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "knowledge_base_id", "contract_id"],
                             ["contracts.tenant_id", "contracts.knowledge_base_id", "contracts.id"]),
        UniqueConstraint("tenant_id", "knowledge_base_id", "contract_id", "id"),
        UniqueConstraint("tenant_id", "knowledge_base_id", "id"),
        UniqueConstraint("contract_id", "number"),
        UniqueConstraint("contract_id", "sha256"),
        Index("ix_contract_versions_tenant_party_a", "tenant_id", "party_a"),
        Index("ix_contract_versions_tenant_party_b", "tenant_id", "party_b"),
        CheckConstraint("file_format IN ('pdf', 'docx')", name="ck_contract_versions_file_format"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    contract_id: Mapped[UUID] = mapped_column(Uuid)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    knowledge_base_id: Mapped[UUID] = mapped_column(Uuid)
    number: Mapped[int]
    filename: Mapped[str] = mapped_column(String(240))
    file_format: Mapped[str] = mapped_column(String(8), default="pdf", server_default="pdf")
    object_key: Mapped[str] = mapped_column(String(60), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    state: Mapped[str] = mapped_column(String(20), default="pending")
    vector_index_fingerprint: Mapped[str | None] = mapped_column(String(64))
    vector_indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    party_a: Mapped[str | None] = mapped_column(String(200))
    party_b: Mapped[str | None] = mapped_column(String(200))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    signed_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    field_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("users.id", name="fk_contract_versions_reviewed_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractChunk(ContractBase):
    __tablename__ = "contract_chunks"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "knowledge_base_id", "version_id"],
                             ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
                              "contract_versions.id"]),
        UniqueConstraint("version_id", "ordinal"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version_id: Mapped[UUID] = mapped_column(Uuid)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    knowledge_base_id: Mapped[UUID] = mapped_column(Uuid)
    ordinal: Mapped[int]
    page: Mapped[int | None]
    text: Mapped[str] = mapped_column(Text)
    source_kind: Mapped[str | None] = mapped_column(String(16))
    source_anchor: Mapped[dict | None] = mapped_column(JSON)
    ocr_confidence: Mapped[float | None] = mapped_column(Float)


def select_version_chunks(version):
    return select(ContractChunk).where(
        ContractChunk.version_id == version.id,
        ContractChunk.tenant_id == version.tenant_id,
        ContractChunk.knowledge_base_id == version.knowledge_base_id,
    ).order_by(ContractChunk.ordinal, ContractChunk.id)


class ContractExtraction(ContractBase):
    __tablename__ = "contract_extractions"

    version_id: Mapped[UUID] = mapped_column(ForeignKey("contract_versions.id"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class ContractFieldReview(ContractBase):
    __tablename__ = "contract_field_reviews"
    __table_args__ = (
        CheckConstraint("action IN ('confirm', 'correct', 'reject')", name="ck_contract_field_review_action"),
        Index("ix_contract_field_reviews_version", "version_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("contract_versions.id"))
    reviewer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    field: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(8))
    candidate: Mapped[dict] = mapped_column(JSON)
    extraction_version: Mapped[str] = mapped_column(String(48))
    previous_value: Mapped[str | None] = mapped_column(String(200))
    value: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractQueryTrace(ContractBase):
    __tablename__ = "contract_query_traces"
    __table_args__ = (Index("ix_contract_query_traces_actor", "tenant_id", "actor_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    question_sha256: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(12))
    result_count: Mapped[int]
    elapsed_ms: Mapped[int]
    details: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractTask(ContractBase):
    __tablename__ = "contract_tasks"
    __table_args__ = (Index("ix_contract_tasks_lease", "status", "lease_until"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("contract_versions.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    stage: Mapped[str] = mapped_column(String(20), default="parse")
    attempts: Mapped[int] = mapped_column(default=0)
    attempt_limit: Mapped[int] = mapped_column(default=3)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    last_error: Mapped[str | None] = mapped_column(String(300))


class ContractStageRun(ContractBase):
    __tablename__ = "contract_stage_runs"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("contract_tasks.id"), primary_key=True)
    attempt: Mapped[int] = mapped_column(primary_key=True)
    stage: Mapped[str] = mapped_column(String(20), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContractOutbox(ContractBase):
    __tablename__ = "contract_outbox"
    __table_args__ = (Index("ix_contract_outbox_pending", "published_at", "available_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("contract_tasks.id"))
    kind: Mapped[str] = mapped_column(String(20), default="index")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContractAudit(ContractBase):
    __tablename__ = "contract_audit"
    __table_args__ = (Index("ix_contract_audit_scope", "tenant_id", "contract_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    actor_id: Mapped[UUID] = mapped_column(Uuid)
    contract_id: Mapped[UUID] = mapped_column(ForeignKey("contracts.id"))
    version_id: Mapped[UUID | None] = mapped_column(ForeignKey("contract_versions.id"))
    action: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractAmendment(ContractBase):
    __tablename__ = "contract_amendments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "base_library_id", "base_contract_id", "base_version_id"],
            ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
             "contract_versions.contract_id", "contract_versions.id"],
            name="fk_contract_amendment_base_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "amendment_library_id", "amendment_contract_id", "amendment_version_id"],
            ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
             "contract_versions.contract_id", "contract_versions.id"],
            name="fk_contract_amendment_amendment_version",
        ),
        ForeignKeyConstraint(
            ["base_version_id", "base_chunk_ordinal"], ["contract_chunks.version_id", "contract_chunks.ordinal"],
            name="fk_contract_amendment_base_chunk",
        ),
        ForeignKeyConstraint(
            ["amendment_version_id", "amendment_chunk_ordinal"],
            ["contract_chunks.version_id", "contract_chunks.ordinal"], name="fk_contract_amendment_amendment_chunk",
        ),
        UniqueConstraint(
            "base_version_id", "base_chunk_ordinal", "amendment_version_id", "amendment_chunk_ordinal", "topic",
            name="uq_contract_amendment_sources_topic",
        ),
        CheckConstraint("base_contract_id <> amendment_contract_id", name="ck_contract_amendment_distinct_contracts"),
        CheckConstraint(
            "topic IN ('payment', 'renewal', 'termination', 'breach', 'other')", name="ck_contract_amendment_topic",
        ),
        Index("ix_contract_amendments_base", "tenant_id", "base_contract_id", "base_version_id", "topic"),
        Index("ix_contract_amendments_amendment", "tenant_id", "amendment_contract_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    base_library_id: Mapped[UUID] = mapped_column(Uuid)
    base_contract_id: Mapped[UUID] = mapped_column(Uuid)
    base_version_id: Mapped[UUID] = mapped_column(Uuid)
    base_chunk_ordinal: Mapped[int]
    amendment_library_id: Mapped[UUID] = mapped_column(Uuid)
    amendment_contract_id: Mapped[UUID] = mapped_column(Uuid)
    amendment_version_id: Mapped[UUID] = mapped_column(Uuid)
    amendment_chunk_ordinal: Mapped[int]
    topic: Mapped[str] = mapped_column(String(20))
    scope_note: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContractAccessAudit(ContractBase):
    __tablename__ = "contract_access_audit"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "library_id"], ["knowledge_bases.tenant_id", "knowledge_bases.id"]),
        ForeignKeyConstraint(["tenant_id", "actor_id"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "department_id"], ["departments.tenant_id", "departments.id"]),
        CheckConstraint("(user_id IS NULL) <> (department_id IS NULL)", name="ck_contract_access_target"),
        CheckConstraint("previous_permission IN ('viewer','editor','admin')", name="ck_contract_access_before"),
        CheckConstraint("new_permission IN ('viewer','editor','admin')", name="ck_contract_access_after"),
        CheckConstraint("COALESCE(previous_permission,'') <> COALESCE(new_permission,'')",
                        name="ck_contract_access_changed"),
        Index("ix_contract_access_history", "tenant_id", "library_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    library_id: Mapped[UUID] = mapped_column(Uuid)
    actor_id: Mapped[UUID] = mapped_column(Uuid)
    user_id: Mapped[UUID | None] = mapped_column(Uuid)
    department_id: Mapped[UUID | None] = mapped_column(Uuid)
    previous_permission: Mapped[str | None] = mapped_column(String(12))
    new_permission: Mapped[str | None] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
