"""An in-process copy of the whole system for tests.

    test -> TestClient -> platform API -> (in-memory transport) -> mock upstreams

No sockets, no waiting, and a clock fixed at the fixture anchor, so every test
sees the same data with the same ages on any day and on any machine.
"""

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from devtools.tokens import PERSONAS, mint_token
from mocks.app import create_mock_app
from mocks.state import Fault, MockState
from platform_api.clock import FixedClock, parse_utc
from platform_api.config import REPO_ROOT, Settings
from platform_api.main import create_app
from platform_api.services import Services

ANCHOR: datetime = parse_utc(json.loads((REPO_ROOT / "fixtures" / "anchor.json").read_text())["now"])

# Test-only values, long enough for HMAC-SHA256. Not used anywhere outside the tests.
TEST_JWT_SECRET = "test-only-jwt-signing-secret-0123456789abcdef"
TEST_WEBHOOK_SECRET = "test-only-webhook-signing-secret-0123456789abcdef"

MOCKS_URL = "http://mocks.test"


async def no_sleep(_: float) -> None:
    """Replaces the backoff wait so retry tests run instantly."""


def make_settings(database_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "jwt_signing_secret": TEST_JWT_SECRET,
        "webhook_signing_secret": TEST_WEBHOOK_SECRET,
        "database_path": database_path,
        "case_system_url": f"{MOCKS_URL}/case-system",
        "entitlement_system_url": f"{MOCKS_URL}/entitlement-system",
        "usage_warehouse_url": f"{MOCKS_URL}/usage-warehouse",
        "webhook_receiver_url": f"{MOCKS_URL}/webhook-receiver/case-escalated",
        # Tests deliver webhooks explicitly with Stack.deliver_webhooks().
        "webhook_dispatcher_enabled": False,
        "log_level": "WARNING",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class Tap(httpx.AsyncBaseTransport):
    """Sits between the platform API and the mocks: records every request, and can replace the answer.

    Set `override` to a function that returns a response, raises an httpx error,
    or returns None to let the request through. It runs INSTEAD of the upstream.

    Set `after` to a function that runs once the upstream HAS handled the request.
    Raising from it simulates an answer lost on the way back: the upstream did
    the work, but the caller never hears.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner
        self.requests: list[httpx.Request] = []
        self.override: Callable[[httpx.Request], httpx.Response | None] | None = None
        self.after: Callable[[httpx.Request], None] | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.override is not None:
            replaced = self.override(request)
            if replaced is not None:
                return replaced
        response = await self._inner.handle_async_request(request)
        if self.after is not None:
            self.after(request)
        return response

    def to(self, path_fragment: str) -> list[httpx.Request]:
        return [request for request in self.requests if path_fragment in request.url.path]


@dataclass
class Stack:
    api: TestClient
    app: FastAPI
    mock_app: FastAPI
    clock: FixedClock
    settings: Settings
    upstream: Tap
    webhooks: Tap

    @property
    def services(self) -> Services:
        return self.app.state.services

    @property
    def mock(self) -> MockState:
        return self.mock_app.state.mock

    def token(self, persona: str = "support", *, agent: str | None = None, **claims: Any) -> str:
        subject, scopes = PERSONAS[persona]
        return mint_token(
            self.settings,
            subject=claims.pop("subject", subject),
            scopes=claims.pop("scopes", scopes),
            agent=agent,
            **claims,
        )

    def auth(self, persona: str = "support", *, agent: str | None = None, **claims: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(persona, agent=agent, **claims)}"}

    def write_headers(self, persona: str = "support", *, agent: str | None = None) -> dict[str, str]:
        """Authorization plus a fresh Idempotency-Key."""
        return {**self.auth(persona, agent=agent), "Idempotency-Key": new_key()}

    def set_fault(self, system: str, mode: str, *, latency_ms: int = 0, fail_count: int = 0) -> None:
        self.mock.faults[system] = Fault(mode=mode, latency_ms=latency_ms, fail_count=fail_count)  # type: ignore[arg-type]

    def upstream_requests(self, system: str) -> int:
        return self.mock.request_counts[system]

    def deliver_webhooks(self) -> int:
        """Run one pass of the webhook dispatcher. Returns the number of attempts made."""
        return self.api.portal.call(self.services.dispatcher.dispatch_due)  # type: ignore[union-attr]

    def audit_rows(self) -> list[dict[str, Any]]:
        """Audit rows, newest first."""
        return self.services.store.audit_recent(limit=200)

    def etag(self, case_id: str) -> str:
        return self.api.get(f"/v1/cases/{case_id}", headers=self.auth()).headers["etag"]

    def escalate(
        self, case_id: str, *, persona: str = "support", agent: str | None = None,
        reason_code: str = "sla_breach", justification: str = "Open beyond the agreed response time.",
    ) -> httpx.Response:
        """Read the case's ETag, then escalate it with a fresh idempotency key."""
        headers = {**self.write_headers(persona, agent=agent), "If-Match": self.etag(case_id)}
        return self.api.post(
            f"/v1/cases/{case_id}/escalate",
            json={"reason_code": reason_code, "justification": justification},
            headers=headers,
        )

    def upstream_comments(self, case_id: str) -> list[dict[str, Any]]:
        """The comments as the case system holds them."""
        return self.mock.cases[case_id]["Comments"]


def new_key() -> str:
    return f"test-{uuid.uuid4().hex}"


@contextmanager
def running_stack(tmp_path: Path, **setting_overrides: Any) -> Iterator[Stack]:
    clock = FixedClock(ANCHOR)
    mock_app = create_mock_app(webhook_secret=TEST_WEBHOOK_SECRET, clock=clock)
    upstream = Tap(httpx.ASGITransport(app=mock_app))
    webhooks = Tap(httpx.ASGITransport(app=mock_app))
    settings = make_settings(tmp_path / "platform.db", **setting_overrides)
    app = create_app(
        settings,
        clock=clock,
        upstream_transport=upstream,
        webhook_transport=webhooks,
        sleep=no_sleep,
    )
    with TestClient(app, base_url="http://api.test") as api:
        yield Stack(
            api=api, app=app, mock_app=mock_app, clock=clock, settings=settings,
            upstream=upstream, webhooks=webhooks,
        )
