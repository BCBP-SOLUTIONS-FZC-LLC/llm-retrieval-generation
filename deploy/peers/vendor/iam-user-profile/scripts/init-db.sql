-- Local dev bootstrap — runs ONCE, as the container's bootstrap superuser
-- (POSTGRES_USER=postgres in docker-compose.yml), when the data volume is
-- first initialised. Re-run it with `make docker-reset` (drops the volume).
-- Production: roles are provisioned by Terraform / RDS IAM; this file is never applied.
-- WARNING: do NOT run this against staging or production.
--
-- Three roles, mirroring production, so row-level security is actually
-- exercised locally (`make rls-check` proves it):
--   postgres               bootstrap superuser — this script only; the
--                          service never connects as it.
--   user_profile_migrator  runs migrations (MIGRATION_DATABASE_URL) and is
--                          the BYPASSRLS system-pool role (SYSTEM_DATABASE_URL).
--                          Owns the schema objects. Not a superuser.
--   user_profile_app       the application pool (via PgBouncer). DML only:
--                          NOSUPERUSER, NOBYPASSRLS — every query is subject
--                          to the FORCE ROW LEVEL SECURITY tenant policies.
--                          cmd/server refuses to start if this role can
--                          bypass RLS.

-- Migrator role: owns schema changes, creates tables, manages RLS policies.
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'user_profile_migrator') THEN
    CREATE ROLE user_profile_migrator LOGIN PASSWORD 'devpassword';
  END IF;
END $$;

-- App role: DML only — no DDL, no BYPASSRLS, no SUPERUSER.
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'user_profile_app') THEN
    CREATE ROLE user_profile_app LOGIN PASSWORD 'devpassword';
  END IF;
END $$;
ALTER ROLE user_profile_app NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;

-- BYPASSRLS: the migrator's data-migration statements run with app.tenant_id
-- unset, and the same role is the system pool for cross-tenant sweeps; under
-- FORCE ROW LEVEL SECURITY both would otherwise see zero rows.
-- CREATEROLE lets migration 000001 provision the admin_readonly
-- compliance-reader role in dev (production provisions it via Terraform per
-- LLD §4.3, so the migrator role there does not need CREATEROLE).
ALTER ROLE user_profile_migrator NOSUPERUSER BYPASSRLS CREATEROLE;

-- Extensions need privileges the migrator does not have in production
-- either; the migration's CREATE EXTENSION IF NOT EXISTS is then a no-op.
CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;

GRANT CONNECT ON DATABASE user_profile TO user_profile_app, user_profile_migrator;
GRANT ALL PRIVILEGES ON DATABASE user_profile TO user_profile_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO user_profile_migrator;
GRANT USAGE ON SCHEMA public TO user_profile_app;

-- The app gets DML on every table and sequence the MIGRATOR creates (the
-- domain migrations and platform-events' outbox tables). FOR ROLE matters:
-- default privileges apply to objects created by the named role — without it
-- they would cover only objects created by this bootstrap superuser, and the
-- app could not read the migrator's tables at all.
ALTER DEFAULT PRIVILEGES FOR ROLE user_profile_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO user_profile_app;
ALTER DEFAULT PRIVILEGES FOR ROLE user_profile_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO user_profile_app;
-- The RLS policies call SECURITY DEFINER functions (app_tenant_id,
-- rls_check_tenant, log_rls_violation) as the querying role.
ALTER DEFAULT PRIVILEGES FOR ROLE user_profile_migrator IN SCHEMA public
  GRANT EXECUTE ON FUNCTIONS TO user_profile_app;
