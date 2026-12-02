"""POST /v1/cases/{case_id}/comments: validation and idempotency."""

import json
from datetime import timedelta

import httpx
import pytest

from platform_api.idempotency import request_fingerprint
from tests.harness import Stack, new_key

PROBLEM = "https://problems.support-platform.example/"
URL = "/v1/cases/CS-10262/comments"


def post(stack: Stack, body: object, headers: dict[str, str] | None = None, url: str = URL) -> httpx.Response:
    return stack.api.post(url, json=body, headers=headers or stack.write_headers())


def test_a_comment_is_created_and_visible_on_the_case(stack: Stack) -> None:
    response = post(stack, {"body": "Called the customer."})

    assert response.status_code == 201
    assert response.headers["location"] == "/v1/cases/CS-10262"
    comment = response.json()
    assert set(comment) == {"id", "author", "body", "created_at"}
    assert comment["body"] == "Called the customer."

    case = stack.api.get("/v1/cases/CS-10262", headers=stack.auth()).json()
    assert case["comments"][-1] == comment


def test_the_author_is_the_authenticated_user_and_cannot_be_chosen(stack: Stack) -> None:
    assert post(stack, {"body": "Mine."}).json()["author"] == "jdoe"

    spoofed = post(stack, {"body": "Posting as someone else.", "author": "ceo"})

    assert spoofed.status_code == 400
    assert spoofed.json()["errors"] == [{"field": "body.author", "message": "Extra inputs are not permitted"}]


def test_a_comment_written_through_an_agent_is_still_authored_by_the_user(stack: Stack) -> None:
    response = post(stack, {"body": "Drafted by the copilot."}, stack.write_headers(agent="support-copilot"))

    assert response.json()["author"] == "jdoe"
    assert stack.audit_rows()[0]["agent"] == "support-copilot"


def test_surrounding_whitespace_is_trimmed(stack: Stack) -> None:
    assert post(stack, {"body": "  padded  \n"}).json()["body"] == "padded"


# ----- Idempotency -----------------------------------------------------------------------


def test_repeating_a_request_with_the_same_key_creates_one_comment(stack: Stack) -> None:
    before = len(stack.upstream_comments("CS-10262"))
    headers = stack.write_headers()

    first = post(stack, {"body": "Retry-safe."}, headers)
    second = post(stack, {"body": "Retry-safe."}, headers)

    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["location"] == first.headers["location"]
    assert "idempotency-replayed" not in first.headers
    assert second.headers["idempotency-replayed"] == "true"
    assert len(stack.upstream_comments("CS-10262")) == before + 1


def test_the_same_key_with_a_different_body_is_rejected(stack: Stack) -> None:
    headers = stack.write_headers()
    post(stack, {"body": "First."}, headers)

    response = post(stack, {"body": "Something else."}, headers)

    assert response.status_code == 422
    assert response.json()["type"] == PROBLEM + "idempotency-key-reused"


def test_the_same_key_on_a_different_case_is_rejected(stack: Stack) -> None:
    headers = stack.write_headers()
    post(stack, {"body": "Same text."}, headers)

    response = post(stack, {"body": "Same text."}, headers, url="/v1/cases/CS-10263/comments")

    assert response.status_code == 422


def test_two_users_may_use_the_same_key_independently(stack: Stack) -> None:
    key = new_key()
    as_jdoe = post(stack, {"body": "Same key."}, {**stack.auth("support"), "Idempotency-Key": key})
    as_service = post(stack, {"body": "Same key."}, {**stack.auth("integration"), "Idempotency-Key": key})

    assert as_jdoe.json()["author"] == "jdoe"
    assert as_service.json()["author"] == "svc-mulesoft"   # not jdoe's stored response
    assert as_jdoe.json()["id"] != as_service.json()["id"]


def test_a_request_arriving_while_the_first_is_still_running_is_409(stack: Stack) -> None:
    key = new_key()
    # The state the first request leaves while it is in flight.
    stack.services.store.idempotency_begin(
        "jdoe", key, request_fingerprint("POST", URL, {"body": "Slow one."}),
        now=stack.clock.now(), ttl=timedelta(hours=24), lock_for=timedelta(seconds=30),
    )

    response = post(stack, {"body": "Slow one."}, {**stack.auth(), "Idempotency-Key": key})

    assert response.status_code == 409
    assert response.json()["type"] == PROBLEM + "idempotency-key-in-use"
    assert response.headers["retry-after"] == "1"


def test_a_failed_request_is_not_remembered_so_the_key_can_be_retried(stack: Stack) -> None:
    before = len(stack.upstream_comments("CS-10262"))
    headers = stack.write_headers()
    stack.set_fault("case-system", "error")
    assert post(stack, {"body": "Try again later."}, headers).status_code == 503

    stack.set_fault("case-system", "ok")
    retried = post(stack, {"body": "Try again later."}, headers)

    assert retried.status_code == 201
    assert "idempotency-replayed" not in retried.headers
    assert len(stack.upstream_comments("CS-10262")) == before + 1


def test_a_transient_upstream_failure_during_a_write_does_not_duplicate_it(stack: Stack) -> None:
    before = len(stack.upstream_comments("CS-10262"))
    stack.set_fault("case-system", "flaky", fail_count=2)

    response = post(stack, {"body": "Written once despite retries."})

    assert response.status_code == 201
    assert len(stack.upstream.to("/comments")) == 3            # two failures, then success
    assert len(stack.upstream_comments("CS-10262")) == before + 1


def test_a_lost_upstream_answer_does_not_duplicate_the_comment(stack: Stack) -> None:
    # The dangerous case: the case system applies the write, but its answer never
    # arrives. The retry carries the same idempotency key, so it is not applied twice.
    before = len(stack.upstream_comments("CS-10262"))
    answers_lost = 0

    def lose_first_answer(request: httpx.Request) -> None:
        nonlocal answers_lost
        if request.url.path.endswith("/comments") and answers_lost == 0:
            answers_lost += 1
            raise httpx.ReadTimeout("answer lost", request=request)

    stack.upstream.after = lose_first_answer
    response = post(stack, {"body": "Exactly once."})

    assert response.status_code == 201
    assert answers_lost == 1
    assert len(stack.upstream.to("/comments")) == 2            # the write was sent twice...
    assert len(stack.upstream_comments("CS-10262")) == before + 1   # ...and applied once


def test_the_idempotency_key_is_forwarded_upstream_scoped_to_the_caller(stack: Stack) -> None:
    headers = stack.write_headers()
    post(stack, {"body": "Check the key."}, headers)

    forwarded = stack.upstream.to("/comments")[0].headers["idempotency-key"]

    assert forwarded == f"jdoe:{headers['Idempotency-Key']}"


@pytest.mark.parametrize(
    "key",
    [b"short", b"has spaces in it", b"x" * 129, b"semi;colon-key", b"na\xefve-key-123"],
)
def test_a_malformed_idempotency_key_is_rejected(stack: Stack, key: bytes) -> None:
    # Non-ASCII bytes are legal in HTTP headers; the API still refuses them.
    response = stack.api.post(
        URL, json={"body": "x"}, headers={**stack.auth(), "Idempotency-Key": key},
    )

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "header.Idempotency-Key"


def test_a_missing_idempotency_key_is_rejected(stack: Stack) -> None:
    response = post(stack, {"body": "x"}, stack.auth())

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "header.Idempotency-Key"


# ----- Validation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "body.body"),
        ({"body": ""}, "body.body"),
        ({"body": "   "}, "body.body"),
        ({"body": "x" * 4001}, "body.body"),
        ({"body": 42}, "body.body"),
        ({"body": None}, "body.body"),
        ({"body": "ok", "internal": True}, "body.internal"),
        (["not", "an", "object"], "body"),
        ("a string", "body"),
    ],
)
def test_invalid_comment_bodies_are_rejected_and_nothing_is_written(stack: Stack, body: object, field: str) -> None:
    response = post(stack, body)

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == field
    assert stack.upstream.to("/comments") == []


def test_the_longest_allowed_comment_is_accepted(stack: Stack) -> None:
    assert post(stack, {"body": "x" * 4000}).status_code == 201


def test_a_body_that_is_not_json_is_rejected(stack: Stack) -> None:
    response = stack.api.post(
        URL, content=b'{"body": ', headers={**stack.write_headers(), "Content-Type": "application/json"}
    )

    assert response.status_code == 400
    assert response.json()["errors"] == [{"field": "body", "message": "The body is not valid JSON."}]


def test_a_non_json_content_type_is_rejected(stack: Stack) -> None:
    response = stack.api.post(
        URL, content=b"body=hello", headers={**stack.write_headers(), "Content-Type": "application/x-www-form-urlencoded"}
    )

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "header.Content-Type"


def test_an_oversized_body_is_413_whether_or_not_its_length_is_declared(stack: Stack) -> None:
    payload = json.dumps({"body": "x" * 20_000}).encode()
    headers = {**stack.write_headers(), "Content-Type": "application/json"}

    declared = stack.api.post(URL, content=payload, headers=headers)
    # A generator body is sent chunked, with no Content-Length to check up front.
    streamed = stack.api.post(URL, content=iter([payload[:10_000], payload[10_000:]]), headers=headers)

    for response in (declared, streamed):
        assert response.status_code == 413
        assert response.json()["type"] == PROBLEM + "payload-too-large"
    assert stack.upstream.to("/comments") == []


def test_commenting_on_an_unknown_case_is_404(stack: Stack) -> None:
    response = post(stack, {"body": "x"}, url="/v1/cases/CS-99999/comments")

    assert response.status_code == 404
    assert response.json()["detail"] == "Case CS-99999 does not exist."


def test_comment_text_is_stored_as_given_and_never_interpreted(stack: Stack) -> None:
    hostile = "<img src=x onerror=alert(1)> '; DROP TABLE cases; -- {{7*7}}"

    response = post(stack, {"body": hostile})

    assert response.status_code == 201
    assert response.json()["body"] == hostile
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_comment_text_is_not_written_to_the_audit_log(stack: Stack) -> None:
    post(stack, {"body": "The customer's phone number is 555-0100."})

    assert "555-0100" not in json.dumps(stack.audit_rows())
    assert stack.audit_rows()[0]["action"] == "add_case_comment"
