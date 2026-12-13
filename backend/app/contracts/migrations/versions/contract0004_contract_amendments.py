"""Add version-bound sources for contract amendment links."""

from alembic import op
import sqlalchemy as sa


revision = "contract0004"
down_revision = "contract0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "contract_amendments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("base_library_id", sa.Uuid(), nullable=False),
        sa.Column("base_contract_id", sa.Uuid(), nullable=False),
        sa.Column("base_version_id", sa.Uuid(), nullable=False),
        sa.Column("base_chunk_ordinal", sa.Integer(), nullable=False),
        sa.Column("amendment_library_id", sa.Uuid(), nullable=False),
        sa.Column("amendment_contract_id", sa.Uuid(), nullable=False),
        sa.Column("amendment_version_id", sa.Uuid(), nullable=False),
        sa.Column("amendment_chunk_ordinal", sa.Integer(), nullable=False),
        sa.Column("topic", sa.String(20), nullable=False),
        sa.Column("scope_note", sa.String(500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "base_library_id", "base_contract_id", "base_version_id"],
            ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
             "contract_versions.contract_id", "contract_versions.id"],
            name="fk_contract_amendment_base_version",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "amendment_library_id", "amendment_contract_id", "amendment_version_id"],
            ["contract_versions.tenant_id", "contract_versions.knowledge_base_id",
             "contract_versions.contract_id", "contract_versions.id"],
            name="fk_contract_amendment_amendment_version",
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id", "base_chunk_ordinal"], ["contract_chunks.version_id", "contract_chunks.ordinal"],
            name="fk_contract_amendment_base_chunk",
        ),
        sa.ForeignKeyConstraint(
            ["amendment_version_id", "amendment_chunk_ordinal"],
            ["contract_chunks.version_id", "contract_chunks.ordinal"], name="fk_contract_amendment_amendment_chunk",
        ),
        sa.UniqueConstraint(
            "base_version_id", "base_chunk_ordinal", "amendment_version_id", "amendment_chunk_ordinal", "topic",
            name="uq_contract_amendment_sources_topic",
        ),
        sa.CheckConstraint("base_contract_id <> amendment_contract_id", name="ck_contract_amendment_distinct_contracts"),
        sa.CheckConstraint(
            "topic IN ('payment', 'renewal', 'termination', 'breach', 'other')", name="ck_contract_amendment_topic",
        ),
    )
    op.create_index("ix_contract_amendments_base", "contract_amendments",
                    ["tenant_id", "base_contract_id", "base_version_id", "topic"])
    op.create_index("ix_contract_amendments_amendment", "contract_amendments", ["tenant_id", "amendment_contract_id"])


def downgrade():
    op.drop_table("contract_amendments")
