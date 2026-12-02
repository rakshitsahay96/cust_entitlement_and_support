-- The store this service owns. Cases, entitlements and usage are NOT here: they
-- belong to the upstream systems and are read through them. What is here is the
-- state the API itself needs to be safe: write deduplication, an audit trail and
-- reliable event delivery.
--
-- All timestamps are ISO 8601 UTC text (e.g. 2026-11-27T12:00:00Z), which sorts
-- correctly as text and is readable in ad-hoc queries.

-- One row per (caller, Idempotency-Key). Lets a retried POST return the first
-- result instead of writing twice.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    principal           TEXT    NOT NULL,   -- token subject: keys are scoped per caller
    idempotency_key     TEXT    NOT NULL,
    request_fingerprint TEXT    NOT NULL,   -- SHA-256 of method, path and body: detects key reuse
    state               TEXT    NOT NULL CHECK (state IN ('in_progress', 'completed')),
    locked_until        TEXT    NOT NULL,   -- an in_progress row older than this is a crashed attempt
    response_status     INTEGER,
    response_headers    TEXT,               -- JSON object
    response_body       TEXT,               -- JSON document
    created_at          TEXT    NOT NULL,
    expires_at          TEXT    NOT NULL,
    PRIMARY KEY (principal, idempotency_key)
) WITHOUT ROWID;

-- Serves the purge of expired keys.
CREATE INDEX IF NOT EXISTS idx_idempotency_expires ON idempotency_keys (expires_at);

-- One row per API request, written after the response is decided. Append-only.
CREATE TABLE IF NOT EXISTS audit_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at    TEXT    NOT NULL,
    correlation_id TEXT    NOT NULL,
    actor          TEXT    NOT NULL,        -- token subject, or 'anonymous'
    agent          TEXT,                    -- the AI agent acting for the actor, if any
    client_id      TEXT,                    -- the OAuth client that obtained the token
    action         TEXT    NOT NULL,        -- operation, e.g. escalate_case
    resource_type  TEXT,
    resource_id    TEXT,
    outcome        TEXT    NOT NULL CHECK (outcome IN ('success', 'denied', 'rejected', 'error')),
    status_code    INTEGER NOT NULL,
    detail         TEXT                     -- JSON object; never request bodies or free text
);

-- "What happened to this case?"
CREATE INDEX IF NOT EXISTS idx_audit_resource ON audit_log (resource_type, resource_id, occurred_at);
-- "What did this person, or this agent, do?"
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log (actor, occurred_at);
CREATE INDEX IF NOT EXISTS idx_audit_agent ON audit_log (agent, occurred_at) WHERE agent IS NOT NULL;
-- Join a log line or a problem response to its audit row.
CREATE INDEX IF NOT EXISTS idx_audit_correlation ON audit_log (correlation_id);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

-- Who receives which events.
CREATE TABLE IF NOT EXISTS webhook_subscriptions (
    id         TEXT    PRIMARY KEY,
    event_type TEXT    NOT NULL,
    url        TEXT    NOT NULL,
    secret_ref TEXT    NOT NULL,            -- NAME of the signing secret, never the secret itself
    active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_event ON webhook_subscriptions (event_type) WHERE active = 1;

-- The outbox: one row per (event, subscription). The dispatcher works through
-- pending rows, so an event survives a restart and a slow receiver does not
-- hold up the request that caused it.
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT    NOT NULL,
    subscription_id TEXT    NOT NULL REFERENCES webhook_subscriptions (id),
    event_type      TEXT    NOT NULL,
    payload         TEXT    NOT NULL,       -- the exact JSON bytes that are signed and sent
    status          TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT    NOT NULL,
    last_error      TEXT,
    created_at      TEXT    NOT NULL,
    delivered_at    TEXT,
    UNIQUE (event_id, subscription_id)
);

-- The dispatcher's only query: pending rows that are due, oldest first.
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON webhook_deliveries (next_attempt_at) WHERE status = 'pending';
