"""Mints local access tokens. Stands in for the identity provider. Development only.

    python -m devtools.tokens support
    python -m devtools.tokens support --agent support-copilot
    python -m devtools.tokens --subject alice --scopes "cases:read customers:read"

The token is printed to stdout and nothing else is, so it can be captured:

    TOKEN=$(make -s token PERSONA=finance)

Tokens are signed with JWT_SIGNING_SECRET from .env. In production the API would
verify tokens issued by the organisation's identity provider and this file would
not exist.
"""

import argparse
import sys
from datetime import datetime, timedelta, timezone

import jwt

from platform_api.config import Settings, get_settings

# persona -> (subject, scopes)
PERSONAS: dict[str, tuple[str, tuple[str, ...]]] = {
    # Support engineer: works cases, cannot see revenue.
    "support": ("jdoe", ("customers:read", "cases:read", "cases:write", "cases:escalate")),
    # Finance analyst: sees ARR, cannot change cases.
    "finance": ("fchen", ("customers:read", "finance:read", "cases:read")),
    # Read-only user.
    "readonly": ("rlee", ("customers:read", "cases:read")),
    # Integration platform (machine to machine): reads and comments, does not escalate.
    "integration": ("svc-mulesoft", ("customers:read", "cases:read", "cases:write")),
}

MAX_TTL_SECONDS = 8 * 3600


def mint_token(
    settings: Settings,
    *,
    subject: str,
    scopes: tuple[str, ...] | list[str],
    agent: str | None = None,
    client_id: str = "local-dev",
    ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> str:
    issued = now or datetime.now(timezone.utc)
    claims: dict[str, object] = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": subject,
        "scope": " ".join(scopes),
        "client_id": client_id,
        "iat": issued,
        "exp": issued + timedelta(seconds=ttl_seconds),
    }
    if agent:
        # RFC 8693 delegation: the user stays the subject, the agent is the actor.
        claims["act"] = {"sub": agent}
    return jwt.encode(claims, settings.jwt_signing_secret.get_secret_value(), algorithm="HS256")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mint a local access token for the platform API.")
    parser.add_argument("persona", nargs="?", choices=sorted(PERSONAS), help="a predefined user")
    parser.add_argument("--subject", help="user ID, instead of a persona")
    parser.add_argument("--scopes", help="space-separated scopes, instead of a persona's")
    parser.add_argument("--agent", help="name of an AI agent acting for the user (adds the 'act' claim)")
    parser.add_argument("--ttl", type=int, default=3600, help="lifetime in seconds (default 3600)")
    args = parser.parse_args(argv)

    if args.persona:
        subject, scopes = PERSONAS[args.persona]
        subject = args.subject or subject
        scopes = tuple(args.scopes.split()) if args.scopes is not None else scopes
    elif args.subject and args.scopes is not None:
        subject, scopes = args.subject, tuple(args.scopes.split())
    else:
        parser.error("give a persona, or both --subject and --scopes")

    if not 0 < args.ttl <= MAX_TTL_SECONDS:
        parser.error(f"--ttl must be between 1 and {MAX_TTL_SECONDS}")

    client_id = args.agent or "local-dev"
    print(mint_token(get_settings(), subject=subject, scopes=scopes, agent=args.agent,
                     client_id=client_id, ttl_seconds=args.ttl))
    return 0


if __name__ == "__main__":
    sys.exit(main())
