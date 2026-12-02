"""The SQLite store: idempotency records, the append-only audit log, the webhook outbox."""

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from platform_api.store import Store, StoredResponse
from tests.harness import ANCHOR

TTL = timedelta(hours=24)
LOCK = timedelta(seconds=30)
RESPONSE = StoredResponse(201, {"Location": "/v1/cases/CS-1"}, {"id": "CM-1"})


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "test.db")
    yield store
    store.close()


def begin(store: Store, *, principal: str = "jdoe", key: str = "key-00001", fingerprint: str = "fp-a",
          at=ANCHOR):
    return store.idempotency_begin(principal, key, fingerprint, now=at, ttl=TTL, lock_for=LOCK)


# ----- Idempotency -------------------------------------------------------------------


def test_a_new_key_starts_and_a_completed_one_replays_the_stored_response(store: Store) -> None:
    assert begin(store).outcome == "started"
    store.idempotency_complete("jdoe", "key-00001", RESPONSE)

    replay = begin(store)

    assert replay.outcome == "replay"
    assert replay.response == RESPONSE


def test_the_same_key_with_a_different_request_is_a_mismatch(store: Store) -> None:
    begin(store, fingerprint="fp-a")
    store.idempotency_complete("jdoe", "key-00001", RESPONSE)

    assert begin(store, fingerprint="fp-b").outcome == "mismatch"


def test_a_second_request_while_the_first_is_running_is_told_so(store: Store) -> None:
    begin(store)

    assert begin(store).outcome == "in_progress"


def test_a_crashed_attempt_can_be_taken_over_once_its_lock_lapses(store: Store) -> None:
    begin(store)   # never completed: the process died

    assert begin(store, at=ANCHOR + timedelta(seconds=29)).outcome == "in_progress"
    assert begin(store, at=ANCHOR + timedelta(seconds=31)).outcome == "started"


def test_a_released_key_can_be_used_again(store: Store) -> None:
    begin(store)
    store.idempotency_release("jdoe", "key-00001")

    assert begin(store).outcome == "started"


def test_release_never_removes_a_completed_record(store: Store) -> None:
    begin(store)
    store.idempotency_complete("jdoe", "key-00001", RESPONSE)
    store.idempotency_release("jdoe", "key-00001")

    assert begin(store).outcome == "replay"


def test_keys_are_scoped_to_the_caller(store: Store) -> None:
    # One user must not be able to read another's stored response by guessing a key.
    begin(store, principal="jdoe")
    store.idempotency_complete("jdoe", "key-00001", RESPONSE)

    assert begin(store, principal="mallory").outcome == "started"


def test_records_expire_after_the_ttl(store: Store) -> None:
    begin(store)
    store.idempotency_complete("jdoe", "key-00001", RESPONSE)

    assert begin(store, at=ANCHOR + TTL + timedelta(seconds=1)).outcome == "started"


# ----- Audit log ----------------------------------------------------------------------


def append(store: Store, **overrides) -> None:
    row = dict(
        occurred_at=ANCHOR, correlation_id="corr-0001", actor="jdoe", agent=None, client_id="local",
        action="escalate_case", resource_type="case", resource_id="CS-1", outcome="success",
        status_code=200, detail={"reason_code": "sla_breach"},
    )
    row.update(overrides)
    store.audit_append(**row)


def test_audit_rows_are_returned_newest_first_with_parsed_detail(store: Store) -> None:
    append(store, correlation_id="first")
    append(store, correlation_id="second", agent="support-copilot")

    rows = store.audit_recent()

    assert [row["correlation_id"] for row in rows] == ["second", "first"]
    assert rows[0]["agent"] == "support-copilot"
    assert rows[1]["detail"] == {"reason_code": "sla_breach"}


def test_the_audit_log_cannot_be_updated_or_deleted(store: Store) -> None:
    append(store)

    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store._db.execute("UPDATE audit_log SET actor = 'someone-else'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store._db.execute("DELETE FROM audit_log")

    assert store.audit_recent()[0]["actor"] == "jdoe"


def test_the_outcome_column_only_accepts_known_values(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        append(store, outcome="maybe")


# ----- Webhook outbox ---------------------------------------------------------------


def test_an_event_is_queued_once_per_active_subscription(store: Store) -> None:
    store.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "SECRET_A", ANCHOR)
    store.subscription_upsert("sub_b", "case.escalated", "http://b.test/hook", "SECRET_B", ANCHOR)
    store.subscription_upsert("sub_c", "case.closed", "http://c.test/hook", "SECRET_C", ANCHOR)

    queued = store.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR)

    assert queued == 2
    assert {d.url for d in store.deliveries_due(ANCHOR)} == {"http://a.test/hook", "http://b.test/hook"}


def test_queueing_the_same_event_twice_does_not_duplicate_it(store: Store) -> None:
    store.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "SECRET_A", ANCHOR)

    assert store.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR) == 1
    assert store.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR) == 0


def test_with_no_subscription_nothing_is_queued(store: Store) -> None:
    assert store.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR) == 0


def test_a_failed_delivery_is_due_again_only_at_its_retry_time(store: Store) -> None:
    store.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "SECRET_A", ANCHOR)
    store.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR)
    delivery = store.deliveries_due(ANCHOR)[0]

    store.delivery_failed(delivery.id, "HTTP 500", retry_at=ANCHOR + timedelta(seconds=30))

    assert store.deliveries_due(ANCHOR + timedelta(seconds=29)) == []
    retried = store.deliveries_due(ANCHOR + timedelta(seconds=30))
    assert retried[0].attempts == 1


def test_delivered_and_abandoned_rows_are_never_due_again_but_are_kept(store: Store) -> None:
    store.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "SECRET_A", ANCHOR)
    store.delivery_enqueue("evt_ok", "case.escalated", "{}", ANCHOR)
    store.delivery_enqueue("evt_dead", "case.escalated", "{}", ANCHOR)
    ok, dead = store.deliveries_due(ANCHOR)

    store.delivery_succeeded(ok.id, ANCHOR)
    store.delivery_failed(dead.id, "HTTP 500", retry_at=None)

    assert store.deliveries_due(ANCHOR + timedelta(days=1)) == []
    assert {row["event_id"]: row["status"] for row in store.deliveries_all()} == {
        "evt_ok": "delivered",
        "evt_dead": "failed",     # kept as a dead letter for inspection
    }


def test_the_store_holds_a_reference_to_the_signing_secret_not_the_secret(store: Store) -> None:
    store.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "WEBHOOK_SIGNING_SECRET", ANCHOR)

    row = store._db.execute("SELECT * FROM webhook_subscriptions").fetchone()

    assert row["secret_ref"] == "WEBHOOK_SIGNING_SECRET"
    assert "secret" not in {key for key in row.keys() if key != "secret_ref"}


def test_data_survives_reopening_the_database(tmp_path: Path) -> None:
    path = tmp_path / "durable.db"
    first = Store(path)
    first.subscription_upsert("sub_a", "case.escalated", "http://a.test/hook", "SECRET_A", ANCHOR)
    first.delivery_enqueue("evt_1", "case.escalated", "{}", ANCHOR)
    first.close()

    second = Store(path)
    try:
        assert [d.event_id for d in second.deliveries_due(ANCHOR)] == ["evt_1"]
    finally:
        second.close()
