"""Live responses match the operation's documented status, media type and schema.

These tests exercise the platform API through the in-process stack and check
every response against openapi.yaml. A status the API returns that the contract
does not list, a wrong Content-Type, or a body that fails the schema is a failure.
"""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx
import pytest

from tests.contract.spec import operations, response_schema, validate_against
from tests.harness import Stack

PROBLEM = "application/problem+json"
JSON = "application/json"


def assert_conforms(response: httpx.Response, method: str, path: str) -> dict[str, Any] | None:
    """Check status, content type and body against the operation. Return the parsed body."""
    operation = _operation(method, path)
    status = str(response.status_code)
    assert status in operation["responses"], (
        f"{method} {path} returned {status}, which is not in the contract "
        f"({sorted(operation['responses'])})"
    )

    schema = response_schema(operation, status)
    content_type = response.headers.get("content-type", "").split(";")[0].strip()

    if schema is None:
        assert response.content == b"" or status == "304"
        return None

    expected_media = PROBLEM if status not in {"200", "201"} else JSON
    if status == "204":
        assert response.content == b""
        return None
    assert content_type == expected_media, f"{method} {path} {status}: {content_type}"

    body = response.json()
    errors = validate_against(schema, body)
    assert errors == [], f"{method} {path} {status}: " + "; ".join(errors)
    assert "x-correlation-id" in response.headers
    return body


def _operation(method: str, path_template: str) -> dict[str, Any]:
    for op_method, op_path, operation in operations():
        if op_method == method and op_path == path_template:
            return operation
    raise AssertionError(f"no operation {method} {path_template}")


# ----- Documented happy paths ------------------------------------------------------------


def test_get_customer_conforms(stack: Stack) -> None:
    response = stack.api.get("/v1/customers/ACC-077", headers=stack.auth("finance"))
    body = assert_conforms(response, "GET", "/v1/customers/{customer_id}")
    assert body is not None and body["entitlement"]["arr_usd"] == 480000


def test_get_customer_redacted_conforms(stack: Stack) -> None:
    response = stack.api.get("/v1/customers/ACC-077", headers=stack.auth("support"))
    body = assert_conforms(response, "GET", "/v1/customers/{customer_id}")
    assert body is not None and "arr_usd" not in body["entitlement"]


def test_get_customer_degraded_conforms(stack: Stack) -> None:
    stack.set_fault("usage-warehouse", "error")
    response = stack.api.get("/v1/customers/ACC-077", headers=stack.auth())
    body = assert_conforms(response, "GET", "/v1/customers/{customer_id}")
    assert body is not None and body["degraded_reasons"] == ["usage_unavailable"]


def test_list_cases_conforms(stack: Stack) -> None:
    response = stack.api.get(
        "/v1/cases",
        params={
            "priority": "P1", "support_tier": "platinum",
            "status": ["open", "in_progress", "escalated"],
            "opened_before": "2026-11-25T12:00:00Z",
            "renewal_from": "2026-11-27", "renewal_to": "2027-02-25",
        },
        headers=stack.auth(),
    )
    body = assert_conforms(response, "GET", "/v1/cases")
    assert body is not None and len(body["data"]) == 5


def test_list_cases_degraded_conforms(stack: Stack) -> None:
    stack.set_fault("entitlement-system", "error")
    response = stack.api.get("/v1/cases", headers=stack.auth())
    body = assert_conforms(response, "GET", "/v1/cases")
    assert body is not None and body["degraded"] is True


def test_get_case_conforms(stack: Stack) -> None:
    response = stack.api.get("/v1/cases/CS-10231", headers=stack.auth())
    body = assert_conforms(response, "GET", "/v1/cases/{case_id}")
    assert body is not None and response.headers["etag"]
    assert body["escalation"] is None


def test_get_case_not_modified_conforms(stack: Stack) -> None:
    etag = stack.etag("CS-10231")
    response = stack.api.get(
        "/v1/cases/CS-10231", headers={**stack.auth(), "If-None-Match": etag}
    )
    assert_conforms(response, "GET", "/v1/cases/{case_id}")
    assert response.status_code == 304


def test_add_comment_conforms(stack: Stack) -> None:
    response = stack.api.post(
        "/v1/cases/CS-10262/comments",
        json={"body": "Contract check."},
        headers=stack.write_headers(),
    )
    body = assert_conforms(response, "POST", "/v1/cases/{case_id}/comments")
    assert body is not None and response.headers["location"] == "/v1/cases/CS-10262"


def test_add_comment_replay_conforms(stack: Stack) -> None:
    headers = stack.write_headers()
    stack.api.post("/v1/cases/CS-10262/comments", json={"body": "Replay."}, headers=headers)
    response = stack.api.post(
        "/v1/cases/CS-10262/comments", json={"body": "Replay."}, headers=headers
    )
    assert_conforms(response, "POST", "/v1/cases/{case_id}/comments")
    assert response.headers["idempotency-replayed"] == "true"


def test_escalate_conforms(stack: Stack) -> None:
    response = stack.escalate("CS-10262")
    body = assert_conforms(response, "POST", "/v1/cases/{case_id}/escalate")
    assert body is not None and body["status"] == "escalated"
    assert response.headers["etag"]


# ----- Documented error paths ------------------------------------------------------------


CASES: list[tuple[str, str, str, Callable[[Stack], httpx.Response]]] = [
    ("GET", "/v1/customers/{customer_id}", "401",
     lambda s: s.api.get("/v1/customers/ACC-007")),
    ("GET", "/v1/customers/{customer_id}", "403",
     lambda s: s.api.get("/v1/customers/ACC-007", headers=s.auth(scopes=["cases:read"]))),
    ("GET", "/v1/customers/{customer_id}", "404",
     lambda s: s.api.get("/v1/customers/ACC-999", headers=s.auth())),
    ("GET", "/v1/customers/{customer_id}", "400",
     lambda s: s.api.get("/v1/customers/ACC-7", headers=s.auth())),
    ("GET", "/v1/cases", "400",
     lambda s: s.api.get("/v1/cases", params={"limit": 1000}, headers=s.auth())),
    ("GET", "/v1/cases", "401",
     lambda s: s.api.get("/v1/cases")),
    ("GET", "/v1/cases", "403",
     lambda s: s.api.get("/v1/cases", headers=s.auth(scopes=["customers:read"]))),
    ("GET", "/v1/cases/{case_id}", "404",
     lambda s: s.api.get("/v1/cases/CS-99999", headers=s.auth())),
    ("POST", "/v1/cases/{case_id}/comments", "400",
     lambda s: s.api.post("/v1/cases/CS-10262/comments", json={"body": ""}, headers=s.write_headers())),
    ("POST", "/v1/cases/{case_id}/comments", "401",
     lambda s: s.api.post("/v1/cases/CS-10262/comments", json={"body": "x"})),
    ("POST", "/v1/cases/{case_id}/comments", "403",
     lambda s: s.api.post("/v1/cases/CS-10262/comments", json={"body": "x"}, headers=s.write_headers("readonly"))),
    ("POST", "/v1/cases/{case_id}/comments", "404",
     lambda s: s.api.post("/v1/cases/CS-99999/comments", json={"body": "x"}, headers=s.write_headers())),
    ("POST", "/v1/cases/{case_id}/comments", "413",
     lambda s: s.api.post(
         "/v1/cases/CS-10262/comments",
         content=json.dumps({"body": "x" * 20_000}).encode(),
         headers={**s.write_headers(), "Content-Type": "application/json"},
     )),
    ("POST", "/v1/cases/{case_id}/comments", "422",
     lambda s: _reuse_key(s)),
    ("POST", "/v1/cases/{case_id}/escalate", "400",
     lambda s: s.api.post(
         "/v1/cases/CS-10262/escalate",
         json={"reason_code": "nope", "justification": "long enough text"},
         headers={**s.write_headers(), "If-Match": s.etag("CS-10262")},
     )),
    ("POST", "/v1/cases/{case_id}/escalate", "409",
     lambda s: s.escalate("CS-10255")),
    ("POST", "/v1/cases/{case_id}/escalate", "412",
     lambda s: s.api.post(
         "/v1/cases/CS-10262/escalate",
         json={"reason_code": "sla_breach", "justification": "Open beyond the agreed response time."},
         headers={**s.write_headers(), "If-Match": '"stale"'},
     )),
    ("POST", "/v1/cases/{case_id}/escalate", "422",
     lambda s: s.escalate("CS-10281")),
    ("POST", "/v1/cases/{case_id}/escalate", "428",
     lambda s: s.api.post(
         "/v1/cases/CS-10262/escalate",
         json={"reason_code": "sla_breach", "justification": "Open beyond the agreed response time."},
         headers=s.write_headers(),
     )),
    ("GET", "/v1/cases", "503",
     lambda s: _case_system_down(s)),
]


def _reuse_key(stack: Stack) -> httpx.Response:
    headers = stack.write_headers()
    stack.api.post("/v1/cases/CS-10262/comments", json={"body": "first"}, headers=headers)
    return stack.api.post("/v1/cases/CS-10262/comments", json={"body": "second"}, headers=headers)


def _case_system_down(stack: Stack) -> httpx.Response:
    stack.set_fault("case-system", "error")
    return stack.api.get("/v1/cases", headers=stack.auth())


@pytest.mark.parametrize(
    ("method", "path", "status", "call"),
    CASES,
    ids=[f"{m} {p} -> {s}" for m, p, s, _ in CASES],
)
def test_documented_error_conforms(
    stack: Stack, method: str, path: str, status: str, call: Callable[[Stack], httpx.Response]
) -> None:
    response = call(stack)

    assert str(response.status_code) == status
    assert_conforms(response, method, path)


def test_webhook_event_conforms(stack: Stack) -> None:
    stack.escalate("CS-10262")
    stack.deliver_webhooks()

    event = stack.mock.received_webhooks[0]["event"]
    from tests.contract.spec import load_spec

    schema = load_spec()["components"]["schemas"]["CaseEscalatedEvent"]
    errors = validate_against(schema, event)
    assert errors == [], "; ".join(errors)
