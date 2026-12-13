from alembic import context


version_table = context.config.get_main_option("version_table", "contract_schema_version")
if context.is_offline_mode():
    context.configure(dialect_name="postgresql", version_table=version_table, literal_binds=True)
else:
    context.configure(connection=context.config.attributes["connection"], version_table=version_table)
with context.begin_transaction():
    context.run_migrations()
