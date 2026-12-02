"""Webhook signing, verification and the outbox dispatcher."""

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from platform_api.clock import FixedClock
from platform_api.store import Store
from platform_api.upstreams.cases import CaseRecord, CommentRecord, EscalationRecord
from platform_api.webhook_signing import WebhookVerificationError, sign, verify
from platform_api.webhooks import WebhookDispatcher, build_case_escalated_event, retry_delay
from tests.harness import ANCHOR

SECRET = "unit-test-webhook-secret-0123456789abcdef"
BODY = b'{"id":"evt_1","type":"case.escalated"}'
TIMESTAMP = int(ANCHOR.timestamp())


def signed_headers(body: bytes = BODY, *, secret: str = SECRET, timestamp: int = TIMESTAMP) -> dict[str, str]:
    return {
        "webhook-id": "evt_1",
        "webhook-timestamp": str(timestamp),
        "webhook-signature": sign(secret, "evt_1", timestamp, body),
    }


# ----- Signature verification -----------------------------------------------------------


def test_a_correctly_signed_request_verifies() -> None:
    verify(SECRET, signed_headers(), BODY, now=ANCHOR)


def test_a_changed_body_fails() -> None:
    with pytest.raises(WebhookVerificationError, match="signature"):
        verify(SECRET, signed_headers(), BODY.replace(b"evt_1", b"evt_2"), now=ANCHOR)


def test_the_wrong_secret_fails() -> None:
    with pytest.raises(WebhookVerificationError, match="signature"):
        verify(SECRET, signed_headers(secret="some-other-secret"), BODY, now=ANCHOR)


def test_a_changed_message_id_fails() -> None:
    # The ID is part of what is signed, so a captured body cannot be replayed under a new ID.
    headers = {**signed_headers(), "webhook-id": "evt_other"}

    with pytest.raises(WebhookVerificationError, match="signature"):
        verify(SECRET, headers, BODY, now=ANCHOR)


def test_a_changed_timestamp_fails() -> None:
    headers = {**signed_headers(), "webhook-timestamp": str(TIMESTAMP + 1)}

    with pytest.raises(WebhookVerificationError, match="signature"):
        verify(SECRET, headers, BODY, now=ANCHOR)


@pytest.mark.parametrize("offset", [-301, 301])
def test_a_request_outside_the_five_minute_window_fails_even_if_signed(offset: int) -> None:
    headers = signed_headers(timestamp=TIMESTAMP + offset)

    with pytest.raises(WebhookVerificationError, match="tolerance"):
        verify(SECRET, headers, BODY, now=ANCHOR)


@pytest.mark.parametrize("missing", ["webhook-id", "webhook-timestamp", "webhook-signature"])
def test_a_missing_header_fails(missing: str) -> None:
    headers = signed_headers()
    del headers[missing]

    with pytest.raises(WebhookVerificationError, match="missing"):
        verify(SECRET, headers, BODY, now=ANCHOR)


def test_any_one_of_several_signatures_may_match_for_secret_rotation() -> None:
    old = sign("old-secret", "evt_1", TIMESTAMP, BODY)
    headers = signed_headers()
    headers["webhook-signature"] = f"{old} {headers['webhook-signature']}"

    verify(SECRET, headers, BODY, now=ANCHOR)


# ----- Dispatcher ------------------------------------------------------------------------


class Receiver:
    def __init__(self, *statuses: int | Exception) -> None:
        self._statuses = list(statuses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self._statuses.pop(0) if self._statuses else 204
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "webhooks.db")
    store.subscription_upsert("sub_a", "case.escalated", "http://receiver.test/hook", "SECRET_REF", ANCHOR)
    yield store
    store.close()


def make_dispatcher(store: Store, receiver: Receiver, clock: FixedClock, max_attempts: int = 3) -> WebhookDispatcher:
    return WebhookDispatcher(
        store, httpx.AsyncClient(transport=httpx.MockTransport(receiver)),
        secrets={"SECRET_REF": SECRET}, clock=clock, max_attempts=max_attempts, timeout_seconds=1,
    )


def status_of(store: Store) -> tuple[str, int]:
    row = store.deliveries_all()[0]
    return row["status"], row["attempts"]


def test_a_queued_event_is_sent_signed_and_marked_delivered(store: Store) -> None:
    receiver, clock = Receiver(204), FixedClock(ANCHOR)
    store.delivery_enqueue("evt_1", "case.escalated", BODY.decode(), ANCHOR)

    attempted = asyncio.run(make_dispatcher(store, receiver, clock).dispatch_due())

    assert attempted == 1
    assert status_of(store) == ("delivered", 1)
    request = receiver.requests[0]
    assert request.content == BODY                       # the stored bytes, unchanged
    verify(SECRET, request.headers, request.content, now=ANCHOR)   # a receiver would accept it


def test_a_failed_delivery_is_retried_with_backoff_and_the_same_event_id(store: Store) -> None:
    receiver, clock = Receiver(500, httpx.ConnectError("down"), 204), FixedClock(ANCHOR)
    dispatcher = make_dispatcher(store, receiver, clock, max_attempts=5)
    store.delivery_enqueue("evt_1", "case.escalated", BODY.decode(), ANCHOR)

    async def scenario() -> None:
        await dispatcher.dispatch_due()
        assert status_of(store) == ("pending", 1)

        assert await dispatcher.dispatch_due() == 0      # not due yet
        clock.advance(timedelta(seconds=2))
        await dispatcher.dispatch_due()
        assert status_of(store) == ("pending", 2)

        clock.advance(timedelta(seconds=4))
        await dispatcher.dispatch_due()
        assert status_of(store) == ("delivered", 3)

    asyncio.run(scenario())

    ids = {request.headers["webhook-id"] for request in receiver.requests}
    assert ids == {"evt_1"}                              # the receiver's deduplication key is stable
    timestamps = [request.headers["webhook-timestamp"] for request in receiver.requests]
    assert len(set(timestamps)) == 3                     # each attempt is signed afresh


def test_after_the_last_attempt_the_delivery_is_kept_as_failed(store: Store) -> None:
    receiver, clock = Receiver(500, 500, 500), FixedClock(ANCHOR)
    dispatcher = make_dispatcher(store, receiver, clock, max_attempts=3)
    store.delivery_enqueue("evt_1", "case.escalated", BODY.decode(), ANCHOR)

    async def scenario() -> None:
        for _ in range(5):
            await dispatcher.dispatch_due()
            clock.advance(timedelta(minutes=10))

    asyncio.run(scenario())

    assert status_of(store) == ("failed", 3)
    assert len(receiver.requests) == 3
    assert store.deliveries_all()[0]["last_error"] == "HTTP 500"


def test_a_redirect_is_a_failure_not_followed(store: Store) -> None:
    receiver, clock = Receiver(307), FixedClock(ANCHOR)
    store.delivery_enqueue("evt_1", "case.escalated", BODY.decode(), ANCHOR)

    asyncio.run(make_dispatcher(store, receiver, clock).dispatch_due())

    assert status_of(store) == ("pending", 1)
    assert len(receiver.requests) == 1


def test_retry_delays_double_and_are_capped() -> None:
    delays = [retry_delay(n).total_seconds() for n in (1, 2, 3, 8, 20)]

    assert delays == [2, 4, 8, 256, 300]


def test_the_event_carries_identifiers_only_never_free_text() -> None:
    escalated = CaseRecord(
        id="CS-1", account_id="ACC-001", subject="Customer SSN is 123-45-6789", priority="P1",
        status="escalated", opened_at=ANCHOR, version=2,
        comments=(CommentRecord("CM-1", "jdoe", "call me on +1 555 0100", ANCHOR),),
        escalation=EscalationRecord(ANCHOR, "jdoe", "sla_breach", "the customer's CEO, Jane Roe, rang"),
    )

    event_id, payload = build_case_escalated_event(escalated, ANCHOR)
    event = json.loads(payload)

    assert event["id"] == event_id and event_id.startswith("evt_")
    assert event["type"] == "case.escalated"
    assert event["data"] == {
        "case_id": "CS-1", "account_id": "ACC-001", "priority": "P1", "status": "escalated",
        "escalated_at": "2026-11-27T12:00:00Z", "escalated_by": "jdoe", "reason_code": "sla_breach",
    }
    for private in ("SSN", "555 0100", "Jane Roe"):
        assert private not in payload
