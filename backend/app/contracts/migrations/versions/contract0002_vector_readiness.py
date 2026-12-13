"""Record which vector configuration has indexed each contract version."""

from alembic import op
import sqlalchemy as sa


revision = "contract0002"
down_revision = "contract0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("contract_versions", sa.Column("vector_index_fingerprint", sa.String(64), nullable=True))
    op.add_column("contract_versions", sa.Column("vector_indexed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("contract_versions", "vector_indexed_at")
    op.drop_column("contract_versions", "vector_index_fingerprint")
