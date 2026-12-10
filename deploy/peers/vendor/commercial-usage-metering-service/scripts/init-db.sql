-- Local dev bootstrap for the `usage` database (LLD §4.1, §4.3).
--
-- In AWS the roles are created by platform IaC; migrations only grant.
-- Locally this script creates them, running as the compose superuser:
--   usage_app     tenant-scoped API work. RLS enforced (NOBYPASSRLS).
--   usage_system  ingest batches, worker, jobs, non-tenant operator routes (sysPool). BYPASSRLS.
--   usage_migrate DDL only (pgcommon migrate, direct DSN).
-- None is a superuser: a superuser bypasses RLS, so the app would never
-- exercise the tenant policies.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'usage_app') THEN
    CREATE ROLE usage_app LOGIN PASSWORD 'devpassword' NOSUPERUSER NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'usage_system') THEN
    CREATE ROLE usage_system LOGIN PASSWORD 'devpassword' NOSUPERUSER BYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'usage_migrate') THEN
    CREATE ROLE usage_migrate LOGIN PASSWORD 'devpassword' NOSUPERUSER;
  END IF;
END
$$;

GRANT CONNECT ON DATABASE usage TO usage_app, usage_system, usage_migrate;
GRANT USAGE ON SCHEMA public TO usage_app, usage_system;
-- Postgres 15+ no longer lets PUBLIC create in schema public.
GRANT USAGE, CREATE ON SCHEMA public TO usage_migrate;

-- btree_gist backs the no-overlap constraint on usage_periods (UP-1). In AWS
-- the IaC creates it with the database; migration 000001 re-declares it with
-- IF NOT EXISTS, which is then a no-op for usage_migrate.
CREATE EXTENSION IF NOT EXISTS btree_gist;
