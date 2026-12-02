"""Outgoing webhooks: building events and delivering them from the outbox.

An event is first written to the `webhook_deliveries` table (the outbox), one row
per subscription, and the request that caused it returns. A background task then
works through the rows that are due. This gives:

* durability: a queued event survives a restart;
* isolation: a slow or failing receiver cannot slow or fail an API request;
* retries: a failed attempt is rescheduled with exponential backoff, and after
  the last attempt the row is kept as `failed` for inspection (a dead letter).

Delivery is therefore at-least-once. Receivers deduplicate on the `webhook-id`
header, which is the event ID and is the same on every attempt.
"""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta

import httpx

from platform_api.clock import Clock, utc_iso
from platform_api.logging_config import log_event
from platform_api.store import Delivery, Store
from platform_api.upstreams.cases import CaseRecord
from platform_api.webhook_signing import sign

logger = logging.getLogger(__name__)

EVENT_CASE_ESCALATED = "case.escalated"
MAX_BACKOFF_SECONDS = 300


def build_case_escalated_event(case: CaseRecord, occurred_at: datetime) -> tuple[str, str]:
    """Return (event ID, JSON payload) for an escalated case.

    The payload is deliberately thin: identifiers and enums only. The free-text
    justification and the subject are left out because they are user-entered and
    may hold personal data; a receiver that needs them reads the case via the API.
    """
    if case.escalation is None:
        raise ValueError("case has not been escalated")
    event_id = f"evt_{uuid.uuid4().hex}"
    event = {
        "id": event_id,
        "type": EVENT_CASE_ESCALATED,
        "api_version": "v1",
        "occurred_at": utc_iso(occurred_at),
        "data": {
            "case_id": case.id,
            "account_id": case.account_id,
            "priority": case.priority,
            "status": case.status,
            "escalated_at": utc_iso(case.escalation.escalated_at),
            "escalated_by": case.escalation.escalated_by,
            "reason_code": case.escalation.reason_code,
        },
    }
    return event_id, json.dumps(event, separators=(",", ":"))


def retry_delay(attempts_made: int) -> timedelta:
    """Wait before the next attempt: 2s, 4s, 8s, ... capped at five minutes."""
    return timedelta(seconds=min(MAX_BACKOFF_SECONDS, 2**attempts_made))


class WebhookDispatcher:
    def __init__(
        self,
        store: Store,
        http: httpx.AsyncClient,
        secrets: dict[str, str],
        clock: Clock,
        max_attempts: int,
        timeout_seconds: float,
    ) -> None:
        self._store = store
        self._http = http
        # secret_ref -> secret. Subscriptions store the reference, never the secret.
        self._secrets = secrets
        self._clock = clock
        self._max_attempts = max_attempts
        self._timeout = timeout_seconds

    async def dispatch_due(self) -> int:
        """Attempt every delivery that is due. Returns how many were attempted."""
        deliveries = self._store.deliveries_due(self._clock.now())
        for delivery in deliveries:
            await self._attempt(delivery)
        return len(deliveries)

    async def run_forever(self, interval_seconds: float) -> None:
        while True:
            try:
                await self.dispatch_due()
            except Exception:
                # The loop must outlive any single failure.
                logger.exception("webhook_dispatch_failed")
            await asyncio.sleep(interval_seconds)

    async def _attempt(self, delivery: Delivery) -> None:
        error = await self._send(delivery)
        now = self._clock.now()
        attempt_number = delivery.attempts + 1

        if error is None:
            self._store.delivery_succeeded(delivery.id, now)
            log_event(
                logger, "webhook_delivered",
                event_id=delivery.event_id, event_type=delivery.event_type, attempt=attempt_number,
            )
            return

        gave_up = attempt_number >= self._max_attempts
        retry_at = None if gave_up else now + retry_delay(attempt_number)
        self._store.delivery_failed(delivery.id, error, retry_at)
        log_event(
            logger, "webhook_delivery_failed", level=logging.WARNING,
            event_id=delivery.event_id, event_type=delivery.event_type,
            attempt=attempt_number, reason=error, gave_up=gave_up,
        )

    async def _send(self, delivery: Delivery) -> str | None:
        """Make one delivery attempt. Returns None on success, or the reason it failed."""
        secret = self._secrets.get(delivery.secret_ref)
        if secret is None:
            return f"unknown secret reference {delivery.secret_ref}"

        body = delivery.payload.encode()
        # Signed per attempt, so a retry is not rejected by the receiver's replay window.
        timestamp = int(self._clock.now().timestamp())
        try:
            response = await self._http.post(
                delivery.url,
                content=body,
                timeout=self._timeout,
                headers={
                    "content-type": "application/json",
                    "webhook-id": delivery.event_id,
                    "webhook-timestamp": str(timestamp),
                    "webhook-signature": sign(secret, delivery.event_id, timestamp, body),
                },
            )
        except httpx.HTTPError as error:
            return type(error).__name__
        if response.is_success:
            return None
        return f"HTTP {response.status_code}"
