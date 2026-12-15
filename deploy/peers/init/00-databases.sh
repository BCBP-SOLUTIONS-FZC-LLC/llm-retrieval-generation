#!/bin/sh
# One Postgres for all peers. Each peer's own scripts/init-db.sql (vendored under vendor/, byte-for-byte
# from the pinned commit) only ever ran against that peer's POSTGRES_DB, so create each database
# here and replay the file against it. Roles use the same names and passwords as the peers' composes.
set -eu
psql() { command psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$@"; }
for p in "org_membership:iam-org-membership" "user_profile:iam-user-profile" \
         "commercial_entitlements:commercial-entitlements-service" "usage:commercial-usage-metering-service"; do
  db=${p%%:*}; repo=${p##*:}
  psql -d postgres -c "CREATE DATABASE $db"
  psql -d "$db" -f "/peers/vendor/$repo/scripts/init-db.sql"
done
# iam-audit-log has no init-db.sql: its migrations create audit_app, audit_reconciler and audit_migrator
# (as NOLOGIN when missing); the server connects as the superuser and sets the role (DB_APP_ROLE).
psql -d postgres -c "CREATE DATABASE audit"
# iam-tender-acl has no init-db.sql: its compose makes tender_acl the POSTGRES_USER (a superuser)
# and owner of the database; its migration creates tender_acl_app and tender_acl_audit_drainer.
psql -d postgres -c "CREATE ROLE tender_acl LOGIN SUPERUSER PASSWORD 'tender_acl'"
psql -d postgres -c "CREATE DATABASE tender_acl OWNER tender_acl"
# iam-catalog-admin has no init-db.sql: its compose makes catalog_admin_app the POSTGRES_USER (a
# superuser) and owner of catalog_admin; the app migrates itself on start.
psql -d postgres -c "CREATE ROLE catalog_admin_app LOGIN SUPERUSER PASSWORD 'changeme'"
psql -d postgres -c "CREATE DATABASE catalog_admin OWNER catalog_admin_app"
