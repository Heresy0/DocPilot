"""Keep the contract database compatible with the shared knowledge-base model."""

import sqlalchemy as sa
from alembic import op

revision = "contract0003"
down_revision = "contract0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "knowledge_bases",
        sa.Column(
            "publication_mode", sa.String(20),
            sa.CheckConstraint("publication_mode IN ('manual', 'auto')", name="ck_knowledge_bases_publication_mode"),
            server_default=sa.text("'manual'"), nullable=False,
        ),
    )


def downgrade():
    op.drop_column("knowledge_bases", "publication_mode")
