"""Per-request plumbing that applies to every route.

For each HTTP request this middleware:

1. takes the caller's X-Correlation-Id, or creates one, and makes it available
   to all log lines and upstream calls made while handling the request;
2. refuses bodies over the size limit (413), from the Content-Length header
   when there is one and by counting bytes as they arrive when there is not;
3. adds the correlation ID, rate-limit and security headers to the response;
4. turns any unhandled exception into a 500 problem that discloses nothing;
5. writes one structured access-log line and, for /v1 requests, one audit row.

It is plain ASGI (not Starlette's BaseHTTPMiddleware) so the context variable
set here is visible inside the route handlers.
"""

import logging
import re
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from platform_api.errors import ProblemError, problem_response
from platform_api.logging_config import correlation_id_var, log_event
from platform_api.services import Services

logger = logging.getLogger(__name__)

CORRELATION_HEADER = b"x-correlation-id"
CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
AUDITED_PREFIX = "/v1/"

# Path parameter -> audited resource type.
RESOURCE_PARAMETERS = {"customer_id": "customer", "case_id": "case"}


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, services: Services) -> None:
        self._app = app
        self._services = services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = {name: value for name, value in scope["headers"]}
        correlation_id = _correlation_id(headers.get(CORRELATION_HEADER))
        token = correlation_id_var.set(correlation_id)
        # Routes record facts here (the caller, rate-limit decision, audit detail).
        state: dict[str, Any] = scope.setdefault("state", {})
        started = time.perf_counter()
        status = 500
        response_started = False
        max_body = self._services.settings.max_body_bytes

        async def send_with_headers(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                message["headers"] = _with_standard_headers(
                    message.get("headers", []), correlation_id, state.get("rate_limit")
                )
            await send(message)

        received = 0

        async def receive_with_limit() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_body:
                    raise _too_large(max_body)
            return message

        try:
            declared = headers.get(b"content-length")
            if declared is not None and declared.isdigit() and int(declared) > max_body:
                # Refused before reading any of the body.
                problem = _too_large(max_body)
                state["problem"] = problem.slug
                await problem_response(problem, scope["path"])(scope, receive, send_with_headers)
            else:
                await self._app(scope, receive_with_limit, send_with_headers)
        except Exception:
            # Logged in full here; the client gets only the correlation ID to quote.
            logger.exception("unhandled_exception")
            if response_started:
                raise
            problem = ProblemError(
                "internal-error", "An unexpected error occurred. Quote the correlation ID when reporting it."
            )
            state["problem"] = problem.slug
            await problem_response(problem, scope["path"])(scope, receive, send_with_headers)
        finally:
            self._record(scope, state, status, correlation_id, time.perf_counter() - started)
            correlation_id_var.reset(token)

    def _record(
        self, scope: Scope, state: dict[str, Any], status: int, correlation_id: str, seconds: float
    ) -> None:
        principal = state.get("principal")
        route = scope.get("route")
        action = getattr(route, "name", None) or "unmatched"
        path: str = scope["path"]
        problem: str | None = state.get("problem")

        log_event(
            logger, "request_completed",
            method=scope["method"], path=path, route=action, status=status, problem=problem,
            duration_ms=round(seconds * 1000, 1),
            actor=principal.subject if principal else None,
            agent=principal.agent if principal else None,
        )

        if not path.startswith(AUDITED_PREFIX):
            return
        resource_type, resource_id = _resource(scope.get("path_params") or {})
        detail = dict(state.get("audit_detail") or {})
        if problem:
            detail["problem"] = problem
        try:
            self._services.store.audit_append(
                occurred_at=self._services.clock.now(),
                correlation_id=correlation_id,
                actor=principal.subject if principal else "anonymous",
                agent=principal.agent if principal else None,
                client_id=principal.client_id if principal else None,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                outcome=_outcome(status),
                status_code=status,
                detail=detail,
            )
        except Exception:
            # The response has already been sent, so this cannot fail the request.
            # It must be loud instead: an alert on this event is the control.
            logger.exception("audit_write_failed")


def _correlation_id(supplied: bytes | None) -> str:
    """Use the caller's ID if it is well formed; otherwise make one.

    The pattern check stops a caller injecting arbitrary text into the logs.
    """
    if supplied is not None:
        candidate = supplied.decode("latin-1")
        if CORRELATION_ID_PATTERN.fullmatch(candidate):
            return candidate
    return uuid.uuid4().hex


def _with_standard_headers(
    headers: list[tuple[bytes, bytes]], correlation_id: str, rate_limit: Any
) -> list[tuple[bytes, bytes]]:
    present = {name.lower() for name, _ in headers}
    result = list(headers)
    result.append((CORRELATION_HEADER, correlation_id.encode()))
    result.append((b"x-content-type-options", b"nosniff"))
    if b"cache-control" not in present:
        # Responses hold customer data and depend on the caller's scopes.
        result.append((b"cache-control", b"no-store"))
    if rate_limit is not None:
        result.append((b"ratelimit-limit", str(rate_limit.limit).encode()))
        result.append((b"ratelimit-remaining", str(rate_limit.remaining).encode()))
        result.append((b"ratelimit-reset", str(rate_limit.reset_seconds).encode()))
    return result


def _resource(path_params: dict[str, Any]) -> tuple[str | None, str | None]:
    for parameter, resource_type in RESOURCE_PARAMETERS.items():
        if parameter in path_params:
            # Truncated: an unvalidated path segment must not bloat the audit table.
            return resource_type, str(path_params[parameter])[:64]
    return None, None


def _outcome(status: int) -> str:
    if status < 400:
        return "success"
    if status in (401, 403, 429):
        return "denied"
    if status < 500:
        return "rejected"
    return "error"


def _too_large(limit: int) -> ProblemError:
    return ProblemError("payload-too-large", f"The request body must not exceed {limit} bytes.")
