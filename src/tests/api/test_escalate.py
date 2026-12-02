"""POST /v1/cases/{case_id}/escalate: rules, concurrency, outbox webhook."""

import json

import httpx
import pytest

from platform_api.webhook_signing import verify
from tests.harness import TEST_WEBHOOK_SECRET, Stack, new_key

PROBLEM = "https://problems.support-platform.example/"


def post_escalate(
    stack: Stack,
    case_id: str,
    *,
    etag: str | None = ...,  # type: ignore[assignment]
    key: str | None = None,
    body: dict | None = None,
    persona: str = "support",
    agent: str | None = None,
) -> httpx.Response:
    headers = {**stack.auth(persona, agent=agent), "Idempotency-Key": key or new_key()}
    if etag is ...:
        headers["If-Match"] = stack.etag(case_id)
    elif etag is not None:
        headers["If-Match"] = etag
    return stack.api.post(
        f"/v1/cases/{case_id}/escalate",
        json=body or {
            "reason_code": "sla_breach",
            "justification": "Open beyond the agreed response time.",
        },
        headers=headers,
    )


# ----- Happy path + outbox ---------------------------------------------------------------


def test_escalating_updates_the_case_and_queues_a_webhook(stack: Stack) -> None:
    before = stack.etag("CS-10262")
    response = stack.escalate("CS-10262")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "escalated"
    assert body["escalation"] == {
        "escalated_at": "2026-11-27T12:00:00Z",
        "escalated_by": "jdoe",
        "reason_code": "sla_breach",
        "justification": "Open beyond the agreed response time.",
    }
    assert response.headers["etag"].startswith('"')
    assert response.headers["etag"] != before

    deliveries = stack.services.store.deliveries_all()
    assert len(deliveries) == 1
    assert deliveries[0]["status"] == "pending"
    assert deliveries[0]["event_type"] == "case.escalated"


def test_the_webhook_is_signed_and_delivered_with_identifiers_only(stack: Stack) -> None:
    stack.escalate("CS-10262")
    assert stack.deliver_webhooks() == 1

    events = stack.mock.received_webhooks
    assert len(events) == 1
    event = events[0]["event"]
    assert event["type"] == "case.escalated"
    assert event["data"]["case_id"] == "CS-10262"
    assert "justification" not in event["data"]
    assert "subject" not in event["data"]
    assert "Open beyond" not in json.dumps(event)

    request = stack.webhooks.to("/case-escalated")[0]
    verify(TEST_WEBHOOK_SECRET, request.headers, request.content, now=stack.clock.now())
    assert stack.services.store.deliveries_all()[0]["status"] == "delivered"


def test_a_replayed_escalation_does_not_queue_another_webhook(stack: Stack) -> None:
    headers = stack.write_headers()
    etag = stack.etag("CS-10262")
    body = {"reason_code": "sla_breach", "justification": "Open beyond the agreed response time."}

    first = stack.api.post("/v1/cases/CS-10262/escalate", json=body, headers={**headers, "If-Match": etag})
    second = stack.api.post("/v1/cases/CS-10262/escalate", json=body, headers={**headers, "If-Match": etag})

    assert first.status_code == second.status_code == 200
    assert second.headers["idempotency-replayed"] == "true"
    assert len(stack.services.store.deliveries_all()) == 1


# ----- Business rules --------------------------------------------------------------------


@pytest.mark.parametrize("case_id", ["CS-10274", "CS-10276", "CS-10255"])
def test_resolved_closed_and_already_escalated_cases_are_409(stack: Stack, case_id: str) -> None:
    response = stack.escalate(case_id)

    assert response.status_code == 409
    assert response.json()["type"] == PROBLEM + "case-not-escalatable"
    assert stack.services.store.deliveries_all() == []


def test_p3_is_refused_for_silver_and_accepted_for_gold(stack: Stack) -> None:
    silver = stack.escalate("CS-10281")  # ACC-009 Silver
    assert silver.status_code == 422
    assert silver.json()["type"] == PROBLEM + "escalation-not-permitted"

    gold = stack.escalate("CS-10288")  # ACC-012 Gold
    assert gold.status_code == 200


def test_p4_cannot_be_escalated_for_any_tier(stack: Stack) -> None:
    response = stack.escalate("CS-10284")

    assert response.status_code == 422
    assert "P4" in response.json()["detail"]


def test_p1_can_still_be_escalated_when_entitlements_are_down(stack: Stack) -> None:
    stack.set_fault("entitlement-system", "error")

    assert stack.escalate("CS-10262").status_code == 200


def test_p3_with_entitlements_down_is_503_not_a_silent_refusal(stack: Stack) -> None:
    # Without the tier the rule cannot be evaluated; guessing "not permitted" would be wrong.
    stack.set_fault("entitlement-system", "error")

    response = stack.escalate("CS-10281")

    assert response.status_code == 503
    assert response.json()["upstream"] == "entitlement_system"


# ----- Optimistic concurrency ------------------------------------------------------------


def test_missing_if_match_is_428(stack: Stack) -> None:
    response = post_escalate(stack, "CS-10262", etag=None)

    assert response.status_code == 428
    assert response.json()["type"] == PROBLEM + "precondition-required"


def test_a_stale_etag_is_412_with_the_current_etag(stack: Stack) -> None:
    stale = stack.etag("CS-10262")
    stack.api.post(
        "/v1/cases/CS-10262/comments",
        json={"body": "Bump."},
        headers=stack.write_headers(),
    )

    response = post_escalate(stack, "CS-10262", etag=stale)

    assert response.status_code == 412
    assert response.json()["type"] == PROBLEM + "precondition-failed"
    assert response.headers["etag"] == stack.etag("CS-10262")
    assert stack.services.store.deliveries_all() == []


def test_the_wildcard_etag_is_not_accepted(stack: Stack) -> None:
    # Accepting "*" would let a client skip the check If-Match exists to enforce.
    response = post_escalate(stack, "CS-10262", etag="*")

    assert response.status_code == 412


def test_a_concurrent_upstream_version_conflict_is_412(stack: Stack) -> None:
    # The case is read with ETag V1; between the check and the write, someone else
    # changes it. The case system returns 409; the API surfaces that as 412.
    etag = stack.etag("CS-10262")
    first_patch = True

    def race(request: httpx.Request) -> httpx.Response | None:
        nonlocal first_patch
        if request.method == "PATCH" and first_patch:
            first_patch = False
            return httpx.Response(409, json={"detail": {"error": "version_conflict"}})
        return None

    stack.upstream.override = race
    response = post_escalate(stack, "CS-10262", etag=etag)

    assert response.status_code == 412
    assert stack.services.store.deliveries_all() == []


# ----- Validation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"justification": "long enough text"}, "body.reason_code"),
        ({"reason_code": "sla_breach"}, "body.justification"),
        ({"reason_code": "other", "justification": "long enough text"}, "body.reason_code"),
        ({"reason_code": "sla_breach", "justification": "too short"}, "body.justification"),
        ({"reason_code": "sla_breach", "justification": "x" * 1001}, "body.justification"),
        ({"reason_code": "sla_breach", "justification": "long enough text", "extra": 1}, "body.extra"),
    ],
)
def test_invalid_escalation_bodies_are_rejected(stack: Stack, body: dict, field: str) -> None:
    response = post_escalate(stack, "CS-10262", body=body)

    assert response.status_code == 400
    assert field in [error["field"] for error in response.json()["errors"]]
    assert all(request.method != "PATCH" for request in stack.upstream.to("/case-system"))


def test_escalating_an_unknown_case_is_404(stack: Stack) -> None:
    response = post_escalate(stack, "CS-99999", etag='"anything"')

    assert response.status_code == 404


def test_every_documented_reason_code_is_accepted(stack: Stack) -> None:
    reasons = [
        "sla_breach", "business_impact", "customer_request",
        "executive_request", "security_incident",
    ]
    open_p1s = ["CS-10262", "CS-10263", "CS-10270", "CS-10271", "CS-10273"]

    for case_id, reason in zip(open_p1s, reasons, strict=True):
        response = stack.escalate(case_id, reason_code=reason, justification="Ten characters.")
        assert response.status_code == 200, response.text
        assert response.json()["escalation"]["reason_code"] == reason


def test_the_escalated_by_is_the_authenticated_user(stack: Stack) -> None:
    response = stack.escalate("CS-10262", agent="support-copilot")

    assert response.json()["escalation"]["escalated_by"] == "jdoe"
    assert stack.audit_rows()[0]["detail"]["reason_code"] == "sla_breach"
    assert "Open beyond" not in json.dumps(stack.audit_rows())
