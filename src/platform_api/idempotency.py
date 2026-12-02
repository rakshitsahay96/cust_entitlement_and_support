"""Idempotent execution of write operations.

    claim the key -> run the operation -> store its response
                  \\-> on any failure: release the key, so the client can retry

Only successful responses are stored. A failed attempt leaves no record, so the
same key can be used again once the cause is fixed (for example after
re-reading a case to get a fresh ETag).
"""

import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from platform_api.auth import Principal
from platform_api.errors import ProblemError
from platform_api.services import Services
from platform_api.store import StoredResponse


def request_fingerprint(method: str, path: str, payload: dict[str, Any]) -> str:
    """Identify a request by what it asks for, so a reused key with a different request is caught."""
    canonical = json.dumps({"method": method, "path": path, "payload": payload}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def run_idempotent(
    services: Services,
    principal: Principal,
    key: str,
    fingerprint: str,
    operation: Callable[[], Awaitable[StoredResponse]],
) -> tuple[StoredResponse, bool]:
    """Run `operation` at most once per (caller, key). Returns (response, was_replayed)."""
    settings = services.settings
    begin = services.store.idempotency_begin(
        principal.subject,
        key,
        fingerprint,
        now=services.clock.now(),
        ttl=timedelta(hours=settings.idempotency_ttl_hours),
        lock_for=timedelta(seconds=settings.idempotency_lock_seconds),
    )

    if begin.outcome == "replay" and begin.response is not None:
        return begin.response, True
    if begin.outcome == "mismatch":
        raise ProblemError("idempotency-key-reused", "Use a new Idempotency-Key for a new request.")
    if begin.outcome == "in_progress":
        raise ProblemError(
            "idempotency-key-in-use",
            "Wait for the first request to finish, then retry.",
            headers={"Retry-After": "1"},
            retry_after_seconds=1,
        )

    try:
        response = await operation()
    except BaseException:
        services.store.idempotency_release(principal.subject, key)
        raise
    services.store.idempotency_complete(principal.subject, key, response)
    return response, False
