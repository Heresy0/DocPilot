"""Keep upload receipts independent of temporary objects."""
import sqlalchemy as sa
from alembic import op

revision = "contract0008"
down_revision = "contract0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "upload_receipts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), primary_key=True),
        sa.Column("upload_id", sa.Uuid(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("contract_versions.id"), nullable=False),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("contract_tasks.id"), nullable=False),
        sa.Column("reused", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT true FROM upload_receipts LIMIT 1")):
        raise RuntimeError("已有上传回执，拒绝删除。")
    op.drop_table("upload_receipts")
