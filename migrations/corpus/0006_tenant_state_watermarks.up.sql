-- The newest `TenantStateChanged` this service has applied for a tenant (LLD rev 2.173, OQ-121).
-- IAM's topics and queues are standard, not FIFO, so a `suspended` can arrive after the `active`
-- that followed it. IAM's `changed_at` is monotonic per tenant (Org & Membership LLD EVT-16) and
-- last-writer-wins on it is IAM's stated way to consume the event: the consumer drops a delivery
-- strictly older than `last_changed_at` and applies an equal one.
--
-- Its own table, not a column of `tenant_lifecycle`: that row is deleted on a reactivation (no row
-- means served), which is when a late `suspended` matters most, and its `changed_at` is this
-- service's own purge-soak clock, not IAM's. Only an applied freeze or restore moves it: `past_due`,
-- `cancelled` and `offboarded` change nothing here, so they must not make an older restore stale.
-- It is left in place by a tenant purge, like `tenant_lifecycle`: a tenant id and a timestamp, no content.
SET ROLE rag_owner;

CREATE TABLE tenant_state_watermarks (
  tenant_id       uuid        PRIMARY KEY,
  last_changed_at timestamptz NOT NULL,   -- IAM's `changed_at` of the newest applied freeze or restore
  updated_at      timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE tenant_state_watermarks ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_state_watermarks FORCE ROW LEVEL SECURITY;
REVOKE ALL ON tenant_state_watermarks FROM PUBLIC;
CREATE POLICY tenant_isolation ON tenant_state_watermarks
  USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- rag_app reads and writes it from the tenant_state consumer. Nothing else reads it: no DELETE,
-- and not rag_activity (the Worker Pool never applies a tenant state).
GRANT SELECT, INSERT, UPDATE ON tenant_state_watermarks TO rag_app;

RESET ROLE;
