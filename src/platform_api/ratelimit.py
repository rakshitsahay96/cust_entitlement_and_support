"""Per-caller rate limiting with a fixed one-minute window.

State is in process memory, which is correct for the single local instance. With
several instances the counters would move to a shared store such as Redis; the
interface would not change.
"""

from dataclasses import dataclass

from platform_api.clock import Clock

WINDOW_SECONDS = 60
# Above this many tracked keys, counters from finished windows are dropped.
PRUNE_THRESHOLD = 10_000


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int


class RateLimiter:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        # key -> (window number, requests counted in that window)
        self._counters: dict[str, tuple[int, int]] = {}

    def check(self, key: str, limit: int) -> RateLimitDecision:
        """Count one request against `key` and say whether it is within `limit`."""
        now = self._clock.now().timestamp()
        window = int(now // WINDOW_SECONDS)
        reset_seconds = max(1, int((window + 1) * WINDOW_SECONDS - now))

        counted_window, count = self._counters.get(key, (window, 0))
        if counted_window != window:
            count = 0

        if count >= limit:
            return RateLimitDecision(False, limit, 0, reset_seconds)

        self._counters[key] = (window, count + 1)
        if len(self._counters) > PRUNE_THRESHOLD:
            self._counters = {k: v for k, v in self._counters.items() if v[0] == window}
        return RateLimitDecision(True, limit, limit - count - 1, reset_seconds)
