# Local PgBouncer user list (dev only)

`userlist.txt` is mounted into the `pgbouncer` service of `docker-compose.yml`. The image writes a user list with only `DB_USER` (`rag_app_login`), so the Worker Pool's engine, which logs in as `rag_activity_login` (a member of `rag_activity`, created by `scripts/init-db.sql`), could not connect through the pooler on a fresh stack ("bouncer config error"). Both entries use the local dev password `devpassword`, the same as `docker-compose.yml`. Production logins are Platform's. If you add a login to `scripts/init-db.sql`, add it here too.
