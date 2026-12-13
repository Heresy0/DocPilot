"""索引任务保留候选文件的制造复核要求。"""

from alembic import op
import sqlalchemy as sa


revision = "c95843bd67c1"
down_revision = "a81f1de9b402"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_indexing_jobs",
        sa.Column("manufacturing_review_required", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("document_indexing_jobs", "manufacturing_review_required")
