"""Keep changes to explicit library grants apart from document actions."""

import sqlalchemy as sa
from alembic import op


revision = "contract0007"
down_revision = "contract0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "contract_access_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("library_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()),
        sa.Column("department_id", sa.Uuid()),
        sa.Column("previous_permission", sa.String(12)),
        sa.Column("new_permission", sa.String(12)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "library_id"], ["knowledge_bases.tenant_id", "knowledge_bases.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "actor_id"], ["users.tenant_id", "users.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "department_id"], ["departments.tenant_id", "departments.id"]),
        sa.CheckConstraint("(user_id IS NULL) <> (department_id IS NULL)", name="ck_contract_access_target"),
        sa.CheckConstraint("previous_permission IN ('viewer','editor','admin')", name="ck_contract_access_before"),
        sa.CheckConstraint("new_permission IN ('viewer','editor','admin')", name="ck_contract_access_after"),
        sa.CheckConstraint("COALESCE(previous_permission,'') <> COALESCE(new_permission,'')",
                           name="ck_contract_access_changed"),
    )
    op.create_index("ix_contract_access_history", "contract_access_audit", ["tenant_id", "library_id", "created_at", "id"])


def downgrade():
    table = sa.table("contract_access_audit")
    if op.get_bind().scalar(sa.select(sa.literal(True)).select_from(table).limit(1)):
        raise RuntimeError("已有授权审计记录，拒绝删除。")
    op.drop_table("contract_access_audit")
