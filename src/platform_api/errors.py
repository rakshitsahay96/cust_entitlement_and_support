"""The error model: every failure is an RFC 9457 problem document.

Raise `ProblemError("<slug>", "detail")` anywhere in request handling. The slug
selects a status and title from PROBLEM_TYPES, so the same problem type always
has the same status and title, as the contract promises.
"""

from typing import Any

from starlette.responses import JSONResponse

from platform_api.logging_config import correlation_id_var

PROBLEM_BASE_URI = "https://problems.support-platform.example/"
PROBLEM_MEDIA_TYPE = "application/problem+json"

# slug -> (HTTP status, title)
PROBLEM_TYPES: dict[str, tuple[int, str]] = {
    "validation-error": (400, "Request validation failed"),
    "unauthenticated": (401, "Authentication required"),
    "insufficient-scope": (403, "Insufficient scope"),
    "not-found": (404, "Resource not found"),
    "method-not-allowed": (405, "Method not allowed"),
    "case-not-escalatable": (409, "Case cannot be escalated in its current status"),
    "idempotency-key-in-use": (409, "A request with this idempotency key is still in progress"),
    "precondition-failed": (412, "The resource has changed"),
    "payload-too-large": (413, "Request body too large"),
    "escalation-not-permitted": (422, "Escalation is not permitted for this case"),
    "idempotency-key-reused": (422, "Idempotency key already used for a different request"),
    "precondition-required": (428, "Precondition required"),
    "rate-limit-exceeded": (429, "Rate limit exceeded"),
    "internal-error": (500, "Internal server error"),
    "upstream-error": (502, "Upstream system returned an invalid response"),
    "upstream-unavailable": (503, "Upstream system unavailable"),
    "upstream-timeout": (504, "Upstream system timed out"),
}


class ProblemError(Exception):
    def __init__(
        self,
        slug: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        **extensions: Any,
    ) -> None:
        super().__init__(detail)
        self.slug = slug
        self.status, self.title = PROBLEM_TYPES[slug]
        self.detail = detail
        self.headers = headers or {}
        self.extensions = extensions


def validation_problem(errors: list[dict[str, str]]) -> ProblemError:
    count = len(errors)
    detail = f"{count} input is invalid." if count == 1 else f"{count} inputs are invalid."
    return ProblemError("validation-error", detail, errors=errors)


def problem_response(problem: ProblemError, instance: str) -> JSONResponse:
    body: dict[str, Any] = {
        "type": PROBLEM_BASE_URI + problem.slug,
        "title": problem.title,
        "status": problem.status,
        "detail": problem.detail,
        "instance": instance,
        "correlation_id": correlation_id_var.get(),
    }
    body.update(problem.extensions)
    return JSONResponse(
        body,
        status_code=problem.status,
        headers=problem.headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )
