"""Authentication (who is calling) and scope checks (what they may do)."""

import base64
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from devtools.tokens import mint_token
from tests.harness import TEST_JWT_SECRET, Stack, make_settings, new_key

CUSTOMER = "/v1/customers/ACC-007"
PROBLEM = "https://problems.support-platform.example/"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_a_request_without_a_token_is_401_with_a_challenge(stack: Stack) -> None:
    response = stack.api.get(CUSTOMER)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == PROBLEM + "unauthenticated"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer ", "token abc", "abc.def.ghi"])
def test_a_malformed_authorization_header_is_401(stack: Stack, header: str) -> None:
    assert stack.api.get(CUSTOMER, headers={"Authorization": header}).status_code == 401


def test_an_expired_token_is_401(stack: Stack) -> None:
    two_hours_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    token = stack.token("support", now=two_hours_ago, ttl_seconds=3600)

    response = stack.api.get(CUSTOMER, headers=bearer(token))

    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]
    assert response.json()["detail"] == "The access token has expired."


def test_a_token_signed_with_another_key_is_401(stack: Stack, tmp_path) -> None:
    other = make_settings(tmp_path / "x.db", jwt_signing_secret="a-different-signing-secret-0123456789abcdef")
    token = mint_token(other, subject="jdoe", scopes=["customers:read"])

    assert stack.api.get(CUSTOMER, headers=bearer(token)).status_code == 401


def test_a_token_for_another_audience_or_issuer_is_401(stack: Stack, tmp_path) -> None:
    for override in ({"jwt_audience": "some-other-api"}, {"jwt_issuer": "https://evil.example"}):
        other = make_settings(tmp_path / "x.db", **override)
        token = mint_token(other, subject="jdoe", scopes=["customers:read"])

        assert stack.api.get(CUSTOMER, headers=bearer(token)).status_code == 401


def test_an_unsigned_token_is_401(stack: Stack) -> None:
    # The classic attack: declare alg "none" and drop the signature.
    def encode(part: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")

    now = int(datetime.now(timezone.utc).timestamp())
    claims = {
        "iss": stack.settings.jwt_issuer, "aud": stack.settings.jwt_audience, "sub": "jdoe",
        "scope": "customers:read finance:read", "iat": now, "exp": now + 3600,
    }
    token = f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(claims)}."

    assert stack.api.get(CUSTOMER, headers=bearer(token)).status_code == 401


@pytest.mark.parametrize("missing", ["sub", "exp", "iat", "iss", "aud"])
def test_a_token_missing_a_required_claim_is_401(stack: Stack, missing: str) -> None:
    now = datetime.now(timezone.utc)
    claims = {
        "iss": stack.settings.jwt_issuer, "aud": stack.settings.jwt_audience, "sub": "jdoe",
        "scope": "customers:read", "iat": now, "exp": now + timedelta(hours=1),
    }
    del claims[missing]
    token = jwt.encode(claims, TEST_JWT_SECRET, algorithm="HS256")

    assert stack.api.get(CUSTOMER, headers=bearer(token)).status_code == 401


def test_the_reason_a_token_was_rejected_is_not_disclosed(stack: Stack, tmp_path) -> None:
    other = make_settings(tmp_path / "x.db", jwt_audience="some-other-api")
    token = mint_token(other, subject="jdoe", scopes=["customers:read"])

    detail = stack.api.get(CUSTOMER, headers=bearer(token)).json()["detail"]

    assert detail == "The access token is not valid for this API."


def test_authentication_is_checked_before_input_validation(stack: Stack) -> None:
    # An anonymous caller learns nothing about what a valid request looks like.
    response = stack.api.get("/v1/cases", params={"limit": "not-a-number"})

    assert response.status_code == 401


# (method, path, the scope the operation needs)
OPERATIONS = [
    ("GET", "/v1/customers/ACC-007", "customers:read"),
    ("GET", "/v1/cases", "cases:read"),
    ("GET", "/v1/cases/CS-10231", "cases:read"),
    ("POST", "/v1/cases/CS-10231/comments", "cases:write"),
    ("POST", "/v1/cases/CS-10231/escalate", "cases:escalate"),
]
ALL_SCOPES = {"customers:read", "finance:read", "cases:read", "cases:write", "cases:escalate"}


@pytest.mark.parametrize(("method", "path", "scope"), OPERATIONS)
def test_each_operation_is_refused_without_its_scope_even_with_every_other_scope(
    stack: Stack, method: str, path: str, scope: str
) -> None:
    headers = {
        **stack.auth(scopes=sorted(ALL_SCOPES - {scope})),
        "Idempotency-Key": new_key(), "If-Match": '"anything"',
    }

    response = stack.api.request(method, path, headers=headers, json={"body": "x"} if method == "POST" else None)

    assert response.status_code == 403
    body = response.json()
    assert body["type"] == PROBLEM + "insufficient-scope"
    assert body["required_scopes"] == [scope]
    assert f'scope="{scope}"' in response.headers["www-authenticate"]


@pytest.mark.parametrize(("method", "path", "scope"), OPERATIONS)
def test_each_operation_is_admitted_with_only_its_scope(
    stack: Stack, method: str, path: str, scope: str
) -> None:
    headers = {**stack.auth(scopes=[scope]), "Idempotency-Key": new_key()}
    body = None
    if path.endswith("/comments"):
        body = {"body": "least privilege check"}
    elif path.endswith("/escalate"):
        # Reading the ETag needs cases:read, which this token lacks, so use a full token for that.
        headers["If-Match"] = stack.etag("CS-10231")
        body = {"reason_code": "sla_breach", "justification": "least privilege check"}

    response = stack.api.request(method, path, headers=headers, json=body)

    assert response.status_code in (200, 201)


def test_a_refused_write_changes_nothing_upstream(stack: Stack) -> None:
    before = len(stack.upstream_comments("CS-10231"))

    stack.api.post("/v1/cases/CS-10231/comments", json={"body": "x"}, headers=stack.write_headers("readonly"))

    assert len(stack.upstream_comments("CS-10231")) == before
    assert stack.upstream.to("/comments") == []


def test_an_agent_token_carries_the_users_scopes_and_names_both(stack: Stack) -> None:
    stack.api.get(CUSTOMER, headers=stack.auth("support", agent="support-copilot"))

    row = stack.audit_rows()[0]
    assert (row["actor"], row["agent"]) == ("jdoe", "support-copilot")


def test_an_agent_cannot_exceed_the_scopes_of_the_user_it_acts_for(stack: Stack) -> None:
    # rlee is read-only. The agent acting for rlee is read-only too.
    response = stack.api.post(
        "/v1/cases/CS-10231/comments", json={"body": "x"},
        headers=stack.write_headers("readonly", agent="support-copilot"),
    )

    assert response.status_code == 403
