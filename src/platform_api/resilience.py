"""Resilient calls to upstream systems: timeout, retry with backoff, circuit breaker.

    attempt -> timeout / connection error / 5xx / 429 -> wait (backoff) -> attempt ...

* Every attempt has a timeout.
* Only requests marked `retryable` are retried: reads, and writes that carry an
  idempotency key the upstream honours. Anything else is attempted once.
* Waits use exponential backoff with full jitter, so retrying clients spread out
  instead of arriving together.
* A circuit breaker per upstream stops calling a system that keeps failing, so
  requests fail fast and the system gets room to recover.

A 4xx answer is a successful conversation with a healthy upstream. It is returned
to the caller to interpret and does not count against the breaker.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx

from platform_api.logging_config import correlation_id_var, log_event

logger = logging.getLogger(__name__)

FailureKind = Literal["unavailable", "timeout", "bad_response"]


class UpstreamError(Exception):
    """An upstream system could not give a usable answer."""

    def __init__(
        self, system: str, kind: FailureKind, reason: str, retry_after_seconds: int | None = None
    ) -> None:
        super().__init__(f"{system}: {reason}")
        self.system = system
        self.kind = kind
        self.reason = reason
        self.retry_after_seconds = retry_after_seconds


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (reset time passes) -> half-open.

    Half-open lets exactly one trial request through. If it succeeds the breaker
    closes; if it fails the breaker opens again for another reset period.
    """

    def __init__(
        self,
        failure_threshold: int,
        reset_seconds: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._reset_seconds = reset_seconds
        self._monotonic = monotonic
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> Literal["closed", "open", "half_open"]:
        if self._opened_at is None:
            return "closed"
        if self._monotonic() - self._opened_at >= self._reset_seconds:
            return "half_open"
        return "open"

    def seconds_until_retry(self) -> int:
        if self._opened_at is None:
            return 0
        return max(1, round(self._reset_seconds - (self._monotonic() - self._opened_at)))

    def allow(self) -> bool:
        state = self.state
        if state == "closed":
            return True
        if state == "half_open" and not self._trial_in_flight:
            self._trial_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._trial_in_flight = False

    def release_trial(self) -> None:
        """Give the trial slot back when a request ended without a verdict (e.g. was cancelled)."""
        self._trial_in_flight = False

    def record_failure(self) -> bool:
        """Count a failure. Returns True if this failure opened the breaker."""
        was_trial = self._trial_in_flight
        self._trial_in_flight = False
        self._consecutive_failures += 1
        if was_trial or self._consecutive_failures >= self._failure_threshold:
            newly_opened = self.state != "open"
            self._opened_at = self._monotonic()
            return newly_opened
        return False


def backoff_delay(attempt: int, base: float, maximum: float, rng: Callable[[], float]) -> float:
    """Full jitter: a random wait between zero and the exponential ceiling for this attempt."""
    ceiling = min(maximum, base * (2 ** (attempt - 1)))
    return rng() * ceiling


class UpstreamClient:
    def __init__(
        self,
        system: str,
        http: httpx.AsyncClient,
        breaker: CircuitBreaker,
        *,
        timeout_seconds: float,
        max_attempts: int,
        backoff_base_seconds: float,
        backoff_max_seconds: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.system = system
        self.breaker = breaker
        self._http = http
        self._timeout = timeout_seconds
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base_seconds
        self._backoff_max = backoff_max_seconds
        self._sleep = sleep
        self._rng = rng

    async def request(self, method: str, url: str, *, retryable: bool, **kwargs: Any) -> httpx.Response:
        """Send a request. Returns any response below 500 except 429; raises UpstreamError otherwise."""
        headers = {"X-Correlation-Id": correlation_id_var.get(), **kwargs.pop("headers", {})}
        attempts = self._max_attempts if retryable else 1
        failure: tuple[FailureKind, str] = ("unavailable", "no attempt made")

        for attempt in range(1, attempts + 1):
            if not self.breaker.allow():
                raise UpstreamError(
                    self.system, "unavailable", "circuit breaker is open",
                    retry_after_seconds=self.breaker.seconds_until_retry(),
                )

            try:
                response = await self._http.request(
                    method, url, headers=headers, timeout=self._timeout, **kwargs
                )
            except httpx.TimeoutException:
                failure = ("timeout", f"no response within {self._timeout}s")
            except httpx.TransportError as error:
                failure = ("unavailable", type(error).__name__)
            except BaseException:
                # Cancelled or an unexpected error: says nothing about the upstream's health.
                self.breaker.release_trial()
                raise
            else:
                if response.status_code < 500 and response.status_code != 429:
                    self.breaker.record_success()
                    return response
                failure = ("unavailable", f"HTTP {response.status_code}")

            opened = self.breaker.record_failure()
            log_event(
                logger, "upstream_attempt_failed", level=logging.WARNING,
                system=self.system, method=method, attempt=attempt, of=attempts,
                reason=failure[1], circuit_opened=opened,
            )
            if attempt < attempts:
                await self._sleep(
                    backoff_delay(attempt, self._backoff_base, self._backoff_max, self._rng)
                )

        kind, reason = failure
        retry_after = self.breaker.seconds_until_retry() if self.breaker.state == "open" else None
        raise UpstreamError(self.system, kind, reason, retry_after_seconds=retry_after)
