"""Bearer token validation and scope checks.

Tokens are JWT access tokens in the shape of RFC 9068: `sub`, `scope` (space
separated), `iss`, `aud`, `exp`, `iat`, and `client_id`. A token obtained by an
AI agent on a user's behalf also has an `act` claim naming the agent (RFC 8693):
`sub` stays the user, so the agent has exactly the user's scopes and every
action is attributable to both.

Locally, tokens are signed with a shared secret (HS256) by src/devtools/tokens.py.
In production they would come from the OIDC provider and be verified against its
published keys (RS256 or ES256 via JWKS); only `_decode` changes.
"""

from dataclasses import dataclass

import jwt
from fastapi import Request

from platform_api.config import Settings
from platform_api.errors import ProblemError

# Pinned so a token cannot choose its own algorithm (e.g. "none").
ALLOWED_ALGORITHMS = ["HS256"]
CLOCK_SKEW_SECONDS = 30

SCOPE_CUSTOMERS_READ = "customers:read"
SCOPE_FINANCE_READ = "finance:read"
SCOPE_CASES_READ = "cases:read"
SCOPE_CASES_WRITE = "cases:write"
SCOPE_CASES_ESCALATE = "cases:escalate"


@dataclass(frozen=True)
class Principal:
    subject: str
    scopes: frozenset[str]
    agent: str | None = None
    client_id: str | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def authenticate(request: Request, settings: Settings) -> Principal:
    """Return the caller, or raise a 401 problem. Stores the principal on the request."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ProblemError(
            "unauthenticated",
            "Send an access token in the Authorization header: 'Bearer <token>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    principal = _decode(token.strip(), settings)
    request.state.principal = principal
    return principal


def require_scope(principal: Principal, scope: str) -> None:
    if not principal.has_scope(scope):
        raise ProblemError(
            "insufficient-scope",
            f"This operation requires the scope {scope}.",
            headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
            required_scopes=[scope],
        )


def _decode(token: str, settings: Settings) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_signing_secret.get_secret_value(),
            algorithms=ALLOWED_ALGORITHMS,
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError as error:
        raise _invalid_token("The access token has expired.") from error
    except jwt.InvalidTokenError as error:
        # The reason (bad signature, wrong audience, ...) is logged by the caller's
        # 401 audit entry only as a status; it is not disclosed to the client.
        raise _invalid_token("The access token is not valid for this API.") from error

    subject = claims.get("sub")
    scope = claims.get("scope", "")
    if not isinstance(subject, str) or not subject or not isinstance(scope, str):
        raise _invalid_token("The access token is not valid for this API.")

    actor = claims.get("act")
    agent = actor.get("sub") if isinstance(actor, dict) else None
    client_id = claims.get("client_id")
    return Principal(
        subject=subject,
        scopes=frozenset(scope.split()),
        agent=agent if isinstance(agent, str) and agent else None,
        client_id=client_id if isinstance(client_id, str) else None,
    )


def _invalid_token(detail: str) -> ProblemError:
    return ProblemError(
        "unauthenticated",
        detail,
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )
