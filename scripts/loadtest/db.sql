-- ONLY the disposable lab created by lab.py. No access to a second database.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
  IF current_database() <> 'contracts' OR to_regclass('public.contract_versions') IS NULL THEN
    RAISE EXCEPTION 'apply the business migrations in the lab first';
  END IF;
END $$;
SELECT format('CREATE ROLE %I LOGIN',role) FROM (VALUES ('upload_app'), ('upload_cleanup'), ('upload_audit'), ('upload_front'), ('upload_worker'), ('upload_relay')) r(role)
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role) \gexec
SELECT format('ALTER ROLE %I PASSWORD %L',role,trim(pg_read_file('/run/secrets/'||secret)))
 FROM (VALUES ('upload_app','pg'), ('upload_cleanup','pg_cleanup'), ('upload_audit','pg_audit'),('upload_front','pg_front'),('upload_worker','pg_worker'),('upload_relay','pg_relay')) r(role,secret) \gexec
SELECT 'CREATE ROLE upload_migrator NOLOGIN' WHERE NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='upload_migrator') \gexec
SELECT 'CREATE ROLE upload_registrar NOLOGIN' WHERE NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='upload_registrar') \gexec
GRANT CREATE ON DATABASE contracts TO upload_migrator;
-- FOR SHARE needs one update privilege on each locked table. Only the
-- non-login function owner has these grants. The runtime only gets EXECUTE.
GRANT SELECT, UPDATE(status) ON public.tenants,public.users,public.departments,public.knowledge_bases TO upload_migrator;
GRANT SELECT, UPDATE(permission) ON public.knowledge_base_user_grants,public.knowledge_base_department_grants TO upload_migrator;
GRANT SELECT, UPDATE(role) ON public.department_memberships TO upload_migrator;
SET LOCAL ROLE upload_migrator;
\i /migrations/001.sql
\i /migrations/002.sql
\i /migrations/003.sql
\i /migrations/004.sql
\i /migrations/005.sql
\i /migrations/006.sql
\i /migrations/007.sql
RESET ROLE;
REVOKE CREATE ON DATABASE contracts FROM upload_migrator;
\i /roles.sql
\i /async_roles.sql
COMMIT;
