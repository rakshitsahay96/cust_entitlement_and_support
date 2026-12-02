"""SQLite access for the tables this service owns. The schema is in schema.sql.

One connection, guarded by a lock. Every operation here is a single short
statement or transaction, so it is called directly from request handlers.
"""

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from platform_api.clock import utc_iso

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


@dataclass(frozen=True)
class StoredResponse:
    status: int
    headers: dict[str, str]
    body: Any


@dataclass(frozen=True)
class IdempotencyBegin:
    """Result of claiming an idempotency key.

    started      the key is new (or its earlier attempt crashed): run the operation
    replay       an identical request already completed: return `response`
    in_progress  an identical request is running right now
    mismatch     the key was used before with a different request
    """

    outcome: Literal["started", "replay", "in_progress", "mismatch"]
    response: StoredResponse | None = None


@dataclass(frozen=True)
class Delivery:
    id: int
    event_id: str
    event_type: str
    payload: str
    attempts: int
    url: str
    secret_ref: str


class Store:
    def __init__(self, path: Path | str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: autocommit, with explicit BEGIN where atomicity matters.
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA_PATH.read_text())

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ----- Idempotency -----------------------------------------------------

    def idempotency_begin(
        self,
        principal: str,
        key: str,
        fingerprint: str,
        now: datetime,
        ttl: timedelta,
        lock_for: timedelta,
    ) -> IdempotencyBegin:
        now_text = utc_iso(now)
        with self._lock:
            # IMMEDIATE takes the write lock up front, so check-then-insert is atomic
            # even with another process on the same file.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM idempotency_keys WHERE expires_at <= ?", (now_text,))
                row = self._db.execute(
                    "SELECT * FROM idempotency_keys WHERE principal = ? AND idempotency_key = ?",
                    (principal, key),
                ).fetchone()

                if row is None:
                    self._db.execute(
                        "INSERT INTO idempotency_keys (principal, idempotency_key, request_fingerprint,"
                        " state, locked_until, created_at, expires_at)"
                        " VALUES (?, ?, ?, 'in_progress', ?, ?, ?)",
                        (principal, key, fingerprint, utc_iso(now + lock_for), now_text, utc_iso(now + ttl)),
                    )
                    result = IdempotencyBegin("started")
                elif row["request_fingerprint"] != fingerprint:
                    result = IdempotencyBegin("mismatch")
                elif row["state"] == "completed":
                    result = IdempotencyBegin(
                        "replay",
                        StoredResponse(
                            status=row["response_status"],
                            headers=json.loads(row["response_headers"]),
                            body=json.loads(row["response_body"]),
                        ),
                    )
                elif row["locked_until"] > now_text:
                    result = IdempotencyBegin("in_progress")
                else:
                    # The earlier attempt never finished and its lock has lapsed: take over.
                    self._db.execute(
                        "UPDATE idempotency_keys SET locked_until = ?"
                        " WHERE principal = ? AND idempotency_key = ?",
                        (utc_iso(now + lock_for), principal, key),
                    )
                    result = IdempotencyBegin("started")
                self._db.execute("COMMIT")
                return result
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def idempotency_complete(self, principal: str, key: str, response: StoredResponse) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE idempotency_keys SET state = 'completed', response_status = ?,"
                " response_headers = ?, response_body = ?"
                " WHERE principal = ? AND idempotency_key = ?",
                (response.status, json.dumps(response.headers), json.dumps(response.body), principal, key),
            )

    def idempotency_release(self, principal: str, key: str) -> None:
        """Forget an attempt that failed, so the client can retry with the same key."""
        with self._lock:
            self._db.execute(
                "DELETE FROM idempotency_keys"
                " WHERE principal = ? AND idempotency_key = ? AND state = 'in_progress'",
                (principal, key),
            )

    # ----- Audit log -------------------------------------------------------

    def audit_append(
        self,
        *,
        occurred_at: datetime,
        correlation_id: str,
        actor: str,
        agent: str | None,
        client_id: str | None,
        action: str,
        resource_type: str | None,
        resource_id: str | None,
        outcome: str,
        status_code: int,
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit_log (occurred_at, correlation_id, actor, agent, client_id, action,"
                " resource_type, resource_id, outcome, status_code, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    utc_iso(occurred_at), correlation_id, actor, agent, client_id, action,
                    resource_type, resource_id, outcome, status_code,
                    json.dumps(detail) if detail else None,
                ),
            )

    def audit_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {**dict(row), "detail": json.loads(row["detail"]) if row["detail"] else None}
            for row in rows
        ]

    # ----- Webhooks --------------------------------------------------------

    def subscription_upsert(
        self, subscription_id: str, event_type: str, url: str, secret_ref: str, now: datetime
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO webhook_subscriptions (id, event_type, url, secret_ref, created_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET event_type = excluded.event_type,"
                " url = excluded.url, secret_ref = excluded.secret_ref, active = 1",
                (subscription_id, event_type, url, secret_ref, utc_iso(now)),
            )

    def delivery_enqueue(self, event_id: str, event_type: str, payload: str, now: datetime) -> int:
        """Queue one delivery per active subscription to the event type. Returns how many."""
        now_text = utc_iso(now)
        with self._lock:
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO webhook_deliveries"
                " (event_id, subscription_id, event_type, payload, next_attempt_at, created_at)"
                " SELECT ?, id, event_type, ?, ?, ? FROM webhook_subscriptions"
                " WHERE event_type = ? AND active = 1",
                (event_id, payload, now_text, now_text, event_type),
            )
            return cursor.rowcount

    def deliveries_due(self, now: datetime, limit: int = 20) -> list[Delivery]:
        with self._lock:
            rows = self._db.execute(
                "SELECT d.id, d.event_id, d.event_type, d.payload, d.attempts, s.url, s.secret_ref"
                " FROM webhook_deliveries d JOIN webhook_subscriptions s ON s.id = d.subscription_id"
                " WHERE d.status = 'pending' AND d.next_attempt_at <= ?"
                " ORDER BY d.next_attempt_at LIMIT ?",
                (utc_iso(now), limit),
            ).fetchall()
        return [Delivery(**dict(row)) for row in rows]

    def delivery_succeeded(self, delivery_id: int, now: datetime) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE webhook_deliveries SET status = 'delivered', attempts = attempts + 1,"
                " delivered_at = ?, last_error = NULL WHERE id = ?",
                (utc_iso(now), delivery_id),
            )

    def delivery_failed(
        self, delivery_id: int, error: str, retry_at: datetime | None
    ) -> None:
        """Record a failed attempt. `retry_at=None` means give up."""
        with self._lock:
            if retry_at is None:
                self._db.execute(
                    "UPDATE webhook_deliveries SET status = 'failed', attempts = attempts + 1,"
                    " last_error = ? WHERE id = ?",
                    (error, delivery_id),
                )
            else:
                self._db.execute(
                    "UPDATE webhook_deliveries SET attempts = attempts + 1, last_error = ?,"
                    " next_attempt_at = ? WHERE id = ?",
                    (error, utc_iso(retry_at), delivery_id),
                )

    def deliveries_all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM webhook_deliveries ORDER BY id").fetchall()
        return [dict(row) for row in rows]
