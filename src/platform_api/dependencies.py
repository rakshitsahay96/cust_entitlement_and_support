"""Request-level helpers shared by the routes: the caller, body parsing, header checks."""

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from fastapi import Request
from pydantic import BaseModel, ValidationError

from platform_api.auth import Principal, authenticate, require_scope
from platform_api.errors import ProblemError, validation_problem
from platform_api.services import Services, get_services

IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")

Model = TypeVar("Model", bound=BaseModel)


def caller(scope: str, *, write: bool = False) -> Callable[[Request], Awaitable[Principal]]:
    """Dependency: authenticate, apply the rate limit, then check the scope.

    The order is deliberate. Rate limiting comes before the scope check so that
    probing for permissions is throttled too.
    """

    async def dependency(request: Request) -> Principal:
        services = get_services(request)
        principal = authenticate(request, services.settings)
        _enforce_rate_limit(request, services, principal, write)
        require_scope(principal, scope)
        return principal

    return dependency


def _enforce_rate_limit(request: Request, services: Services, principal: Principal, write: bool) -> None:
    settings = services.settings
    if principal.agent:
        # An agent gets its own, lower budget per user it acts for.
        key = f"agent:{principal.agent}:{principal.subject}"
        limit = settings.agent_rate_limit_per_minute
    else:
        key = f"user:{principal.subject}"
        limit = settings.rate_limit_per_minute

    decision = services.rate_limiter.check(key, limit)
    # The middleware turns this into RateLimit-* response headers.
    request.state.rate_limit = decision
    if decision.allowed and write and principal.agent:
        # Writes by agents have a second, much smaller budget.
        write_decision = services.rate_limiter.check(f"{key}:write", settings.agent_write_limit_per_minute)
        if not write_decision.allowed:
            decision = write_decision
            request.state.rate_limit = decision

    if not decision.allowed:
        raise ProblemError(
            "rate-limit-exceeded",
            f"Limit of {decision.limit} requests per minute exceeded.",
            headers={"Retry-After": str(decision.reset_seconds)},
            retry_after_seconds=decision.reset_seconds,
        )


def require_idempotency_key(value: str | None) -> str:
    if value is None:
        raise validation_problem(
            [{"field": "header.Idempotency-Key", "message": "Idempotency-Key is required for this operation."}]
        )
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        raise validation_problem(
            [{
                "field": "header.Idempotency-Key",
                "message": "Must be 8 to 128 characters: letters, digits, '.', '_', ':' or '-'.",
            }]
        )
    return value


async def parse_body(request: Request, model: type[Model]) -> Model:
    """Read and validate a JSON body.

    Done here, not by declaring the model as a handler parameter, so that it runs
    after authentication: an unauthenticated caller gets 401, never a description
    of what is wrong with their payload.
    """
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise validation_problem(
            [{"field": "header.Content-Type", "message": "Content-Type must be application/json."}]
        )
    try:
        raw = json.loads(await request.body())
    except ValueError as error:
        raise validation_problem([{"field": "body", "message": "The body is not valid JSON."}]) from error
    try:
        return model.model_validate(raw)
    except ValidationError as error:
        raise validation_problem(validation_errors(error.errors(), prefix="body")) from error


def validation_errors(errors: list[Any], prefix: str | None = None) -> list[dict[str, str]]:
    """Convert pydantic errors to the contract's {field, message} entries.

    `prefix` is where the input came from when the errors do not say so themselves
    (pydantic model errors start at the field; FastAPI's start at "query", "path", ...).
    The rejected value is never echoed back: it may be a secret or personal data.
    """
    result = []
    for error in errors:
        parts = [str(part) for part in error["loc"] if not isinstance(part, int)]
        if prefix:
            # Always added, even for a field that is itself called "body".
            parts.insert(0, prefix)
        result.append({"field": ".".join(parts), "message": error["msg"]})
    return result
