"""End-to-end resilience: retries, circuit breaker, and upstream problem types."""

import httpx

from tests.harness import Stack

PROBLEM = "https://problems.support-platform.example/"


def test_a_flaky_case_system_is_retried_transparently(stack: Stack) -> None:
    stack.set_fault("case-system", "flaky", fail_count=2)

    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 200
    assert len(response.json()["data"]) == 20
    assert stack.upstream_requests("case-system") == 3


def test_an_exhausted_retry_budget_is_503_naming_the_system(stack: Stack) -> None:
    stack.set_fault("case-system", "error")

    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 503
    body = response.json()
    assert body["type"] == PROBLEM + "upstream-unavailable"
    assert body["upstream"] == "case_system"
    assert "Retry-After" in response.headers


def test_the_circuit_breaker_opens_and_fails_fast(stack: Stack) -> None:
    stack.set_fault("case-system", "error")
    # Two requests of 3 attempts each trip the threshold of 5.
    stack.api.get("/v1/cases", headers=stack.auth())
    stack.api.get("/v1/cases", headers=stack.auth())
    before = stack.upstream_requests("case-system")

    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 503
    assert response.json()["detail"].endswith("unavailable. Try again later.")
    assert stack.upstream_requests("case-system") == before  # no further calls


def test_the_breaker_recovers_after_its_reset_period(stack: Stack) -> None:
    stack.set_fault("case-system", "error")
    stack.api.get("/v1/cases", headers=stack.auth())
    stack.api.get("/v1/cases", headers=stack.auth())
    stack.set_fault("case-system", "ok")
    # The breaker measures recovery with a monotonic clock, not the request clock.
    breaker = stack.services.cases._upstream.breaker
    assert breaker.state == "open"
    breaker._opened_at = breaker._monotonic() - breaker._reset_seconds

    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 200
    assert breaker.state == "closed"


def test_a_timeout_is_504(stack: Stack) -> None:
    # ASGI transports share the event loop, so a real wait is not how timeouts are
    # observed here; raising ReadTimeout is the same path UpstreamClient takes.
    def hang(request: httpx.Request) -> httpx.Response | None:
        if "case-system" in request.url.path:
            raise httpx.ReadTimeout("slow", request=request)
        return None

    stack.upstream.override = hang
    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 504
    assert response.json()["type"] == PROBLEM + "upstream-timeout"
    assert response.json()["upstream"] == "case_system"


def test_a_malformed_upstream_payload_is_502(stack: Stack) -> None:
    def garbage(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/cases") and request.method == "GET":
            return httpx.Response(200, text="not-json")
        return None

    stack.upstream.override = garbage
    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.status_code == 502
    assert response.json()["type"] == PROBLEM + "upstream-error"
    assert response.json()["upstream"] == "case_system"


def test_one_broken_upstream_does_not_trip_another(stack: Stack) -> None:
    # Trip the case-system breaker.
    stack.set_fault("case-system", "error")
    stack.api.get("/v1/cases", headers=stack.auth())
    stack.api.get("/v1/cases", headers=stack.auth())

    # The entitlement path is independent.
    response = stack.api.get("/v1/customers/ACC-007", headers=stack.auth())

    assert response.status_code == 200


def test_correlation_id_is_forwarded_to_upstreams(stack: Stack) -> None:
    stack.api.get(
        "/v1/cases",
        headers={**stack.auth(), "X-Correlation-Id": "forward-me-00000001"},
    )

    forwarded = stack.upstream.to("/case-system")[0].headers.get("x-correlation-id")
    assert forwarded == "forward-me-00000001"


def test_an_unknown_path_and_wrong_method_are_problem_documents(stack: Stack) -> None:
    missing = stack.api.get("/v1/nope", headers=stack.auth())
    wrong = stack.api.delete("/v1/cases/CS-10262", headers=stack.auth())

    assert missing.status_code == 404
    assert missing.headers["content-type"] == "application/problem+json"
    assert wrong.status_code == 405
    assert wrong.json()["type"] == PROBLEM + "method-not-allowed"
    assert "allow" in wrong.headers
