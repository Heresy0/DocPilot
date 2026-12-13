"""为知识库提供独立的文档发布策略。"""

from alembic import op
import sqlalchemy as sa


revision = "a81f1de9b402"
down_revision = "4d2f7a9c1b60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_bases",
        sa.Column(
            "publication_mode",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'manual'"),
        ),
    )
    op.create_check_constraint(
        "ck_knowledge_bases_publication_mode",
        "knowledge_bases",
        "publication_mode IN ('manual', 'auto')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_knowledge_bases_publication_mode",
        "knowledge_bases",
        type_="check",
    )
    op.drop_column("knowledge_bases", "publication_mode")
