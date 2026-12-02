"""The fixed-window rate limiter."""

from datetime import timedelta

from platform_api.clock import FixedClock
from platform_api.ratelimit import RateLimiter
from tests.harness import ANCHOR


def test_requests_within_the_limit_are_allowed_and_counted_down() -> None:
    limiter = RateLimiter(FixedClock(ANCHOR))

    decisions = [limiter.check("user:jdoe", limit=3) for _ in range(3)]

    assert [d.allowed for d in decisions] == [True, True, True]
    assert [d.remaining for d in decisions] == [2, 1, 0]


def test_the_request_over_the_limit_is_refused_with_the_time_to_wait() -> None:
    clock = FixedClock(ANCHOR + timedelta(seconds=20))   # 20s into a one-minute window
    limiter = RateLimiter(clock)
    for _ in range(3):
        limiter.check("user:jdoe", limit=3)

    refused = limiter.check("user:jdoe", limit=3)

    assert refused.allowed is False
    assert refused.remaining == 0
    assert refused.reset_seconds == 40


def test_the_count_resets_in_the_next_window() -> None:
    clock = FixedClock(ANCHOR)
    limiter = RateLimiter(clock)
    for _ in range(4):
        limiter.check("user:jdoe", limit=3)

    clock.advance(timedelta(seconds=60))

    assert limiter.check("user:jdoe", limit=3).allowed is True


def test_callers_are_counted_separately() -> None:
    limiter = RateLimiter(FixedClock(ANCHOR))
    for _ in range(4):
        limiter.check("user:jdoe", limit=3)

    assert limiter.check("user:fchen", limit=3).allowed is True
    assert limiter.check("agent:support-copilot:jdoe", limit=3).allowed is True


def test_a_refused_request_does_not_extend_the_block() -> None:
    clock = FixedClock(ANCHOR)
    limiter = RateLimiter(clock)
    for _ in range(100):
        limiter.check("user:jdoe", limit=3)   # hammering while blocked

    clock.advance(timedelta(seconds=60))

    assert limiter.check("user:jdoe", limit=3).remaining == 2
