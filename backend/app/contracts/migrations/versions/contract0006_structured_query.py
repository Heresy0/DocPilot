"""Add version-bound extraction, field reviews and query traces."""

import sqlalchemy as sa
from alembic import op


revision = "contract0006"
down_revision = "contract0005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "contract_extractions",
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("contract_versions.id"), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )
    op.create_table(
        "contract_field_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("contract_versions.id"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("field", sa.String(16), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("candidate", sa.JSON(), nullable=False),
        sa.Column("extraction_version", sa.String(48), nullable=False),
        sa.Column("previous_value", sa.String(200)),
        sa.Column("value", sa.String(200)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('confirm', 'correct', 'reject')", name="ck_contract_field_review_action"),
    )
    op.create_index("ix_contract_field_reviews_version", "contract_field_reviews", ["version_id", "created_at", "id"])
    op.create_table(
        "contract_query_traces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("question_sha256", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contract_query_traces_actor", "contract_query_traces", ["tenant_id", "actor_id", "created_at"])


def downgrade():
    tables = ("contract_query_traces", "contract_field_reviews", "contract_extractions")
    connection = op.get_bind()
    if any(connection.scalar(sa.select(sa.literal(True)).select_from(sa.table(name)).limit(1)) for name in tables):
        raise RuntimeError("结构化提取、字段复核或查询追踪已有数据，不能直接删除新表。")
    for name in tables:
        op.drop_table(name)
