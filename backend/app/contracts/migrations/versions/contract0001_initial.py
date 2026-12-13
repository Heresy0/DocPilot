"""Create the independent contract workspace schema."""
from alembic import op
import sqlalchemy as sa

revision = "contract0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('tenants',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('max_document_count', sa.Integer(), server_default=sa.text('1000'), nullable=False),
    sa.Column('max_storage_bytes', sa.BigInteger(), server_default=sa.text('10737418240'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_tenants_status'),
    sa.CheckConstraint('max_document_count >= 1', name='ck_tenants_max_document_count'),
    sa.CheckConstraint('max_storage_bytes >= 1', name='ck_tenants_max_storage_bytes'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('departments',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_departments_status'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_departments_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_departments_tenant_name')
    )
    op.create_table('knowledge_bases',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('visibility', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_knowledge_bases_status'),
    sa.CheckConstraint("visibility IN ('company', 'restricted')", name='ck_knowledge_bases_visibility'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_knowledge_bases_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_knowledge_bases_tenant_name')
    )
    op.create_index('ix_knowledge_bases_tenant_status', 'knowledge_bases', ['tenant_id', 'status'], unique=False)
    op.create_table('users',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('external_subject', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_users_status'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'external_subject', name='uq_users_tenant_external_subject'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_users_tenant_id')
    )
    op.create_index('ix_users_tenant_status', 'users', ['tenant_id', 'status'], unique=False)
    op.create_table('contracts',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.String(length=100), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('kind', sa.String(length=60), nullable=False),
    sa.Column('current_version_id', sa.Uuid(), nullable=True),
    sa.Column('current_version_no', sa.Integer(), nullable=False),
    sa.Column('latest_version_no', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id', 'id', 'current_version_id'], ['contract_versions.tenant_id', 'contract_versions.knowledge_base_id', 'contract_versions.contract_id', 'contract_versions.id'], name='fk_contract_current_version', use_alter=True),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id'], ['knowledge_bases.tenant_id', 'knowledge_bases.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'knowledge_base_id', 'id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_contracts_tenant_library', 'contracts', ['tenant_id', 'knowledge_base_id'], unique=False)
    op.create_table('department_memberships',
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('department_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("role IN ('member', 'manager')", name='ck_department_memberships_role'),
    sa.ForeignKeyConstraint(['tenant_id', 'department_id'], ['departments.tenant_id', 'departments.id'], name='fk_memberships_department', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id', 'user_id'], ['users.tenant_id', 'users.id'], name='fk_memberships_user', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('tenant_id', 'department_id', 'user_id')
    )
    op.create_index('ix_memberships_tenant_user', 'department_memberships', ['tenant_id', 'user_id'], unique=False)
    op.create_table('knowledge_base_department_grants',
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('department_id', sa.Uuid(), nullable=False),
    sa.Column('permission', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("permission IN ('viewer', 'editor', 'admin')", name='ck_kb_department_grants_permission'),
    sa.ForeignKeyConstraint(['tenant_id', 'department_id'], ['departments.tenant_id', 'departments.id'], name='fk_kb_department_grants_department', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id'], ['knowledge_bases.tenant_id', 'knowledge_bases.id'], name='fk_kb_department_grants_kb', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('tenant_id', 'knowledge_base_id', 'department_id')
    )
    op.create_index('ix_kb_department_grants_department', 'knowledge_base_department_grants', ['tenant_id', 'department_id'], unique=False)
    op.create_table('knowledge_base_user_grants',
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('permission', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("permission IN ('viewer', 'editor', 'admin')", name='ck_kb_user_grants_permission'),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id'], ['knowledge_bases.tenant_id', 'knowledge_bases.id'], name='fk_kb_user_grants_kb', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id', 'user_id'], ['users.tenant_id', 'users.id'], name='fk_kb_user_grants_user', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('tenant_id', 'knowledge_base_id', 'user_id')
    )
    op.create_index('ix_kb_user_grants_user', 'knowledge_base_user_grants', ['tenant_id', 'user_id'], unique=False)
    op.create_table('contract_versions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('contract_id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('filename', sa.String(length=240), nullable=False),
    sa.Column('object_key', sa.String(length=60), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('state', sa.String(length=20), nullable=False),
    sa.Column('party_a', sa.String(length=200), nullable=True),
    sa.Column('party_b', sa.String(length=200), nullable=True),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=True),
    sa.Column('signed_on', sa.Date(), nullable=True),
    sa.Column('expires_on', sa.Date(), nullable=True),
    sa.Column('field_evidence', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id', 'contract_id'], ['contracts.tenant_id', 'contracts.knowledge_base_id', 'contracts.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('contract_id', 'number'),
    sa.UniqueConstraint('contract_id', 'sha256'),
    sa.UniqueConstraint('object_key'),
    sa.UniqueConstraint('tenant_id', 'knowledge_base_id', 'contract_id', 'id'),
    sa.UniqueConstraint('tenant_id', 'knowledge_base_id', 'id')
    )
    op.create_index('ix_contract_versions_tenant_party_a', 'contract_versions', ['tenant_id', 'party_a'], unique=False)
    op.create_index('ix_contract_versions_tenant_party_b', 'contract_versions', ['tenant_id', 'party_b'], unique=False)
    op.create_table('contract_audit',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('actor_id', sa.Uuid(), nullable=False),
    sa.Column('contract_id', sa.Uuid(), nullable=False),
    sa.Column('version_id', sa.Uuid(), nullable=True),
    sa.Column('action', sa.String(length=40), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['contract_id'], ['contracts.id'], ),
    sa.ForeignKeyConstraint(['version_id'], ['contract_versions.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_contract_audit_scope', 'contract_audit', ['tenant_id', 'contract_id', 'created_at'], unique=False)
    op.create_table('contract_chunks',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('version_id', sa.Uuid(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('page', sa.Integer(), nullable=True),
    sa.Column('text', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'knowledge_base_id', 'version_id'], ['contract_versions.tenant_id', 'contract_versions.knowledge_base_id', 'contract_versions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('version_id', 'ordinal')
    )
    op.create_table('contract_tasks',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('version_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('stage', sa.String(length=20), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('attempt_limit', sa.Integer(), nullable=False),
    sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('lease_token', sa.Uuid(), nullable=True),
    sa.Column('last_error', sa.String(length=300), nullable=True),
    sa.ForeignKeyConstraint(['version_id'], ['contract_versions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('version_id')
    )
    op.create_index('ix_contract_tasks_lease', 'contract_tasks', ['status', 'lease_until'], unique=False)
    op.create_table('contract_outbox',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('task_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['task_id'], ['contract_tasks.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_contract_outbox_pending', 'contract_outbox', ['published_at', 'available_at'], unique=False)
    op.create_table('contract_stage_runs',
    sa.Column('task_id', sa.Uuid(), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('stage', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['task_id'], ['contract_tasks.id'], ),
    sa.PrimaryKeyConstraint('task_id', 'attempt', 'stage')
    )

    if op.get_bind().dialect.name == "postgresql":
        op.create_foreign_key(
            "fk_contract_current_version", "contracts", "contract_versions",
            ["tenant_id", "knowledge_base_id", "id", "current_version_id"],
            ["tenant_id", "knowledge_base_id", "contract_id", "id"],
        )
