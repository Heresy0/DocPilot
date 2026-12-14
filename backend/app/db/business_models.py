"""Business grants and immutable access bindings, separate from document grants."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import conversation_models, models, quality_models  # noqa: F401 -- 注册复合外键引用的目标表。
from .base import Base


def bounded_columns(prefix, names):
    return tuple(CheckConstraint(f"length({name}) BETWEEN 1 AND 64 AND trim({name}) = {name}",
                                 name=f"ck_{prefix}_{name}") for name in names)


class BusinessScopeGrant(Base):
    __tablename__ = "business_scope_grants"
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    source_system_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plant_code: Mapped[str] = mapped_column(String(64), primary_key=True)
    permission: Mapped[str] = mapped_column(String(8), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"],
                             name="fk_business_grants_user", ondelete="CASCADE"),
        CheckConstraint("permission IN ('view','review')", name="ck_business_grants_permission"),
        *bounded_columns("business_grants", ("source_system_id", "plant_code")),
    )


class ConversationBusinessBinding(Base):
    __tablename__ = "conversation_business_bindings"
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    source_system_id: Mapped[str] = mapped_column(String(64), nullable=False)
    plant_code: Mapped[str] = mapped_column(String(64), nullable=False)
    work_order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    operation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    job_card_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    step_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    step_guidance_sha256: Mapped[str | None] = mapped_column(String(64),nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "conversation_id"], ["conversations.tenant_id", "conversations.id"],
                             name="fk_business_binding_conversation", ondelete="CASCADE"),
        CheckConstraint("length(payload_sha256) = 64", name="ck_business_binding_hash"),
        *bounded_columns("business_binding", ("source_system_id", "plant_code", "work_order_id", "source_revision")),
        *bounded_columns('business_binding', ('operation_id', 'job_card_id')),
        CheckConstraint('job_card_id IS NULL OR operation_id IS NOT NULL', name='ck_business_binding_execution_parent'),
        *bounded_columns('business_binding', ('batch_id', 'step_id')),
        CheckConstraint('step_id IS NULL OR batch_id IS NOT NULL',name='ck_business_binding_batch_parent'),
        CheckConstraint('batch_id IS NULL OR operation_id IS NULL',name='ck_business_binding_execution_kind'),
        CheckConstraint('step_guidance_sha256 IS NULL OR length(step_guidance_sha256)=64',name='ck_business_binding_guidance_hash'),
    )


class QARunBusinessScope(Base):
    __tablename__ = "qa_run_business_scopes"
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    source_system_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plant_code: Mapped[str] = mapped_column(String(64), primary_key=True)
    work_order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "run_id"], ["qa_runs.tenant_id", "qa_runs.id"],
                             name="fk_business_scope_run", ondelete="CASCADE"),
        *bounded_columns("business_scope", ("source_system_id", "plant_code", "work_order_id")),
        Index("ix_qa_run_business_scope_access", "tenant_id", "source_system_id", "plant_code", "run_id"),
        # 授权记录不作为外键目标，撤权后历史访问限制仍须有效。
    )


class StepGuidanceRevision(Base):
    """Append-only reviewed assignments; upstream records are never edited."""
    __tablename__='step_guidance_revisions'
    id: Mapped[UUID]=mapped_column(Uuid,primary_key=True,default=uuid4)
    tenant_id: Mapped[UUID]=mapped_column(Uuid,nullable=False)
    knowledge_base_id: Mapped[UUID]=mapped_column(Uuid,nullable=False)
    source_system_id: Mapped[str]=mapped_column(String(64),nullable=False)
    plant_code: Mapped[str]=mapped_column(String(64),nullable=False)
    work_order_id: Mapped[str]=mapped_column(String(64),nullable=False)
    batch_id: Mapped[str]=mapped_column(String(64),nullable=False)
    step_id: Mapped[str]=mapped_column(String(64),nullable=False)
    revision: Mapped[int]=mapped_column(Integer,nullable=False)
    state: Mapped[str]=mapped_column(String(12),nullable=False)
    payload_json: Mapped[dict]=mapped_column(JSON,nullable=False)
    payload_sha256: Mapped[str]=mapped_column(String(64),nullable=False)
    actor_user_id: Mapped[UUID]=mapped_column(Uuid,nullable=False)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False)
    __table_args__=(
        ForeignKeyConstraint(['tenant_id','knowledge_base_id'],['knowledge_bases.tenant_id','knowledge_bases.id'],ondelete='CASCADE'),
        ForeignKeyConstraint(['tenant_id','actor_user_id'],['users.tenant_id','users.id']),
        UniqueConstraint('tenant_id','knowledge_base_id','source_system_id','plant_code','work_order_id','batch_id','step_id','revision',name='uq_step_guidance_revision'),
        CheckConstraint('revision > 0',name='ck_step_guidance_revision'),
        CheckConstraint("state IN ('draft','reviewed','withdrawn')",name='ck_step_guidance_state'),
        CheckConstraint('length(payload_sha256)=64',name='ck_step_guidance_digest'),
        *bounded_columns('step_guidance',('source_system_id','plant_code','work_order_id','batch_id','step_id')),
    )
