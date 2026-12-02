"""In-memory state of the mock upstream systems. Reset to the fixtures on every start."""

import threading
from dataclasses import dataclass, field
from typing import Literal

from fastapi import Request

from mocks.fixtures import Fixtures
from platform_api.clock import Clock

SYSTEMS = ("case-system", "entitlement-system", "usage-warehouse", "webhook-receiver")

FaultMode = Literal["ok", "error", "slow", "flaky"]


@dataclass
class Fault:
    """How one mock system misbehaves.

    ok     normal responses
    error  every request gets HTTP 503
    slow   every request waits latency_ms before answering
    flaky  the next fail_count requests get HTTP 503, then it recovers
    """

    mode: FaultMode = "ok"
    latency_ms: int = 0
    fail_count: int = 0


@dataclass
class MockState:
    clock: Clock
    fixtures: Fixtures
    webhook_secret: str
    cases: dict[str, dict] = field(default_factory=dict)
    faults: dict[str, Fault] = field(default_factory=dict)
    request_counts: dict[str, int] = field(default_factory=dict)
    # Idempotency-Key -> (status code, body) for write requests already handled.
    handled_writes: dict[str, tuple[int, dict]] = field(default_factory=dict)
    received_webhooks: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    _next_comment_number: int = 1

    def __post_init__(self) -> None:
        for case in self.fixtures.cases:
            record = dict(case)
            record["version"] = 1
            record["Comments"] = [
                {"id": self.new_comment_id(), **comment} for comment in case["Comments"]
            ]
            self.cases[record["id"]] = record
        self.reset_faults()

    def new_comment_id(self) -> str:
        comment_id = f"CM-{self._next_comment_number:05d}"
        self._next_comment_number += 1
        return comment_id

    def reset_faults(self) -> None:
        self.faults = {system: Fault() for system in SYSTEMS}
        self.request_counts = {system: 0 for system in SYSTEMS}


def get_state(request: Request) -> MockState:
    return request.app.state.mock
