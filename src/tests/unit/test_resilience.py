"""Timeouts, retries with backoff, and the circuit breaker."""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from platform_api.resilience import CircuitBreaker, UpstreamClient, UpstreamError, backoff_delay


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Script:
    """An upstream that plays back a list of outcomes, one per request."""

    def __init__(self, *outcomes: int | Exception) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        outcome = self._outcomes.pop(0) if self._outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome, json={"ok": outcome == 200})


def make_client(
    script: Callable[[httpx.Request], httpx.Response],
    *,
    breaker: CircuitBreaker | None = None,
    max_attempts: int = 3,
    sleeps: list[float] | None = None,
) -> UpstreamClient:
    async def record_sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return UpstreamClient(
        "case_system",
        httpx.AsyncClient(transport=httpx.MockTransport(script)),
        breaker or CircuitBreaker(failure_threshold=5, reset_seconds=15),
        timeout_seconds=2, max_attempts=max_attempts,
        backoff_base_seconds=0.1, backoff_max_seconds=1.0,
        sleep=record_sleep, rng=lambda: 1.0,   # rng=1.0: always the backoff ceiling
    )


def call(client: UpstreamClient, *, retryable: bool = True) -> httpx.Response:
    return asyncio.run(client.request("GET", "http://upstream.test/x", retryable=retryable))


# ----- Retries ---------------------------------------------------------------------


def test_a_transient_failure_is_retried_and_the_caller_sees_success() -> None:
    script, sleeps = Script(503, 503, 200), []
    response = call(make_client(script, sleeps=sleeps))

    assert response.status_code == 200
    assert script.calls == 3
    assert sleeps == [0.1, 0.2]   # exponential: base, then double


def test_retries_stop_at_the_attempt_limit() -> None:
    script = Script(503, 503, 503, 200)

    with pytest.raises(UpstreamError) as raised:
        call(make_client(script, max_attempts=3))

    assert script.calls == 3
    assert raised.value.kind == "unavailable"
    assert raised.value.system == "case_system"


def test_a_request_not_marked_retryable_is_attempted_once() -> None:
    # A write without an idempotency key must never be sent twice.
    script = Script(503, 200)

    with pytest.raises(UpstreamError):
        call(make_client(script), retryable=False)

    assert script.calls == 1


def test_a_timeout_is_retried_and_reported_as_a_timeout() -> None:
    script = Script(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"))

    with pytest.raises(UpstreamError) as raised:
        call(make_client(script))

    assert script.calls == 3
    assert raised.value.kind == "timeout"


def test_a_connection_error_is_retried() -> None:
    script = Script(httpx.ConnectError("refused"), 200)

    assert call(make_client(script)).status_code == 200
    assert script.calls == 2


@pytest.mark.parametrize("status", [400, 404, 409, 422])
def test_a_4xx_answer_is_returned_not_retried(status: int) -> None:
    # The upstream is healthy and has answered; retrying would get the same answer.
    script = Script(status)

    assert call(make_client(script)).status_code == status
    assert script.calls == 1


def test_429_from_an_upstream_is_retried() -> None:
    script = Script(429, 200)

    assert call(make_client(script)).status_code == 200


def test_backoff_grows_exponentially_is_capped_and_has_full_jitter() -> None:
    ceiling = [backoff_delay(n, base=0.1, maximum=1.0, rng=lambda: 1.0) for n in range(1, 7)]
    assert ceiling == [0.1, 0.2, 0.4, 0.8, 1.0, 1.0]

    assert backoff_delay(3, base=0.1, maximum=1.0, rng=lambda: 0.0) == 0.0
    assert backoff_delay(3, base=0.1, maximum=1.0, rng=lambda: 0.5) == 0.2


# ----- Circuit breaker ---------------------------------------------------------------


def test_the_breaker_opens_after_consecutive_failures() -> None:
    breaker = CircuitBreaker(failure_threshold=3, reset_seconds=15, monotonic=FakeTime())

    assert [breaker.record_failure() for _ in range(3)] == [False, False, True]
    assert breaker.state == "open"
    assert breaker.allow() is False


def test_a_success_resets_the_failure_count() -> None:
    breaker = CircuitBreaker(failure_threshold=3, reset_seconds=15, monotonic=FakeTime())

    breaker.record_failure()
    breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()
    breaker.record_failure()

    assert breaker.state == "closed"   # never three in a row


def test_half_open_admits_one_trial_and_closes_on_success() -> None:
    time = FakeTime()
    breaker = CircuitBreaker(failure_threshold=1, reset_seconds=15, monotonic=time)
    breaker.record_failure()

    time.now += 15
    assert breaker.state == "half_open"
    assert breaker.allow() is True      # the trial
    assert breaker.allow() is False     # everyone else still waits

    breaker.record_success()
    assert breaker.state == "closed"
    assert breaker.allow() is True


def test_a_failed_trial_reopens_the_breaker_for_a_full_period() -> None:
    time = FakeTime()
    breaker = CircuitBreaker(failure_threshold=5, reset_seconds=15, monotonic=time)
    for _ in range(5):
        breaker.record_failure()

    time.now += 15
    assert breaker.allow() is True
    breaker.record_failure()            # one failure is enough in half-open

    assert breaker.state == "open"
    assert breaker.seconds_until_retry() == 15


def test_an_open_breaker_fails_fast_without_calling_the_upstream() -> None:
    script = Script(*[503] * 10)
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=15, monotonic=FakeTime())
    client = make_client(script, breaker=breaker, max_attempts=2)

    with pytest.raises(UpstreamError):
        call(client)
    assert script.calls == 2

    with pytest.raises(UpstreamError) as raised:
        call(client)
    assert script.calls == 2                       # no further requests were sent
    assert raised.value.reason == "circuit breaker is open"
    assert raised.value.retry_after_seconds == 15


def test_the_upstream_recovers_through_the_half_open_trial() -> None:
    time = FakeTime()
    script = Script(503, 503, 200)
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=15, monotonic=time)
    client = make_client(script, breaker=breaker, max_attempts=2)

    with pytest.raises(UpstreamError):
        call(client)
    time.now += 15

    assert call(client).status_code == 200
    assert breaker.state == "closed"


def test_4xx_answers_do_not_trip_the_breaker() -> None:
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=15, monotonic=FakeTime())
    client = make_client(Script(*[404] * 10), breaker=breaker)

    for _ in range(5):
        call(client)

    assert breaker.state == "closed"
