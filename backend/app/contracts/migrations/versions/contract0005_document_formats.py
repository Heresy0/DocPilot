"""Record document formats, citation anchors and scan review metadata."""

import sqlalchemy as sa
from alembic import op


revision = "contract0005"
down_revision = "contract0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("contract_versions", sa.Column("reviewed_at", sa.DateTime(timezone=True)))
    if op.get_context().dialect.name == "sqlite":
        # Keep SQLite's existing version table and its inbound foreign keys intact.
        op.execute("ALTER TABLE contract_versions ADD COLUMN file_format VARCHAR(8) DEFAULT 'pdf' NOT NULL "
                   "CONSTRAINT ck_contract_versions_file_format CHECK (file_format IN ('pdf', 'docx'))")
        op.execute("ALTER TABLE contract_versions ADD COLUMN reviewed_by CHAR(32) "
                   "CONSTRAINT fk_contract_versions_reviewed_by REFERENCES users (id)")
    else:
        op.add_column("contract_versions", sa.Column("file_format", sa.String(8), nullable=False, server_default="pdf"))
        op.add_column("contract_versions", sa.Column("reviewed_by", sa.Uuid()))
        op.create_check_constraint("ck_contract_versions_file_format", "contract_versions",
                                   "file_format IN ('pdf', 'docx')")
        op.create_foreign_key("fk_contract_versions_reviewed_by", "contract_versions", "users", ["reviewed_by"], ["id"])
    op.add_column("contract_chunks", sa.Column("source_kind", sa.String(16)))
    op.add_column("contract_chunks", sa.Column("source_anchor", sa.JSON()))
    op.add_column("contract_chunks", sa.Column("ocr_confidence", sa.Float()))


def downgrade():
    connection = op.get_bind()
    versions = sa.table("contract_versions", sa.column("file_format"), sa.column("reviewed_at"), sa.column("state"))
    documents_need_metadata = sa.or_(versions.c.file_format != "pdf", versions.c.reviewed_at.is_not(None),
                                     versions.c.state == "awaiting_review")
    if connection.scalar(sa.select(sa.literal(True)).where(documents_need_metadata).limit(1)):
        raise RuntimeError("存在 DOCX 或扫描件审核资料，不能降级合同文档格式迁移。")
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint("fk_contract_versions_reviewed_by", "contract_versions", type_="foreignkey")
        op.drop_constraint("ck_contract_versions_file_format", "contract_versions", type_="check")
    for column in ("ocr_confidence", "source_anchor", "source_kind"):
        op.drop_column("contract_chunks", column)
    for column in ("reviewed_by", "reviewed_at", "file_format"):
        op.drop_column("contract_versions", column)
