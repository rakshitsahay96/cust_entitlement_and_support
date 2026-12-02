"""Rate-limit headers, agent write budgets, and the per-request audit trail."""

from pathlib import Path

import pytest

from tests.harness import Stack, running_stack

PROBLEM = "https://problems.support-platform.example/"


def test_every_authenticated_response_carries_rate_limit_headers(stack: Stack) -> None:
    response = stack.api.get("/v1/cases", headers=stack.auth())

    assert response.headers["ratelimit-limit"] == "120"
    assert response.headers["ratelimit-remaining"] == "119"
    assert int(response.headers["ratelimit-reset"]) >= 1


def test_exceeding_the_limit_is_429_with_retry_after(tmp_path: Path) -> None:
    with running_stack(tmp_path, rate_limit_per_minute=3) as stack:
        headers = stack.auth()
        statuses = [stack.api.get("/v1/cases", headers=headers).status_code for _ in range(4)]

        assert statuses == [200, 200, 200, 429]
        refused = stack.api.get("/v1/cases", headers=headers)
        assert refused.json()["type"] == PROBLEM + "rate-limit-exceeded"
        assert refused.headers["retry-after"] == refused.headers["ratelimit-reset"]
        assert refused.json()["retry_after_seconds"] == int(refused.headers["retry-after"])


def test_agents_have_a_lower_budget_than_direct_users(tmp_path: Path) -> None:
    with running_stack(tmp_path, rate_limit_per_minute=100, agent_rate_limit_per_minute=2) as stack:
        agent = stack.auth(agent="support-copilot")
        user = stack.auth()

        assert [stack.api.get("/v1/cases", headers=agent).status_code for _ in range(3)] == [200, 200, 429]
        assert stack.api.get("/v1/cases", headers=user).status_code == 200


def test_agents_have_a_separate_write_budget(tmp_path: Path) -> None:
    with running_stack(
        tmp_path, agent_rate_limit_per_minute=100, agent_write_limit_per_minute=2
    ) as stack:
        agent = stack.auth(agent="support-copilot")

        # Reads still succeed after the write budget is spent.
        for _ in range(2):
            assert stack.api.post(
                "/v1/cases/CS-10262/comments",
                json={"body": "one"},
                headers={**agent, "Idempotency-Key": f"w-{_}-abcdefgh"},
            ).status_code == 201
        refused = stack.api.post(
            "/v1/cases/CS-10262/comments",
            json={"body": "one"},
            headers={**agent, "Idempotency-Key": "w-2-abcdefgh"},
        )
        assert refused.status_code == 429
        assert stack.api.get("/v1/cases", headers=agent).status_code == 200


def test_callers_do_not_share_a_rate_limit_bucket(tmp_path: Path) -> None:
    with running_stack(tmp_path, rate_limit_per_minute=2) as stack:
        for _ in range(2):
            stack.api.get("/v1/cases", headers=stack.auth("support"))
        assert stack.api.get("/v1/cases", headers=stack.auth("support")).status_code == 429
        assert stack.api.get("/v1/cases", headers=stack.auth("finance")).status_code == 200


# ----- Audit trail -----------------------------------------------------------------------


def test_every_v1_request_leaves_an_audit_row(stack: Stack) -> None:
    stack.api.get("/v1/customers/ACC-007", headers=stack.auth())
    stack.api.get("/v1/cases/CS-99999", headers=stack.auth())
    stack.api.get("/healthz")

    actions = {(row["action"], row["outcome"], row["status_code"]) for row in stack.audit_rows()}
    assert ("get_customer", "success", 200) in actions
    assert ("get_case", "rejected", 404) in actions
    assert all(row["action"] != "healthz" for row in stack.audit_rows())


def test_denied_and_anonymous_requests_are_audited(stack: Stack) -> None:
    stack.api.get("/v1/customers/ACC-007")
    stack.api.post(
        "/v1/cases/CS-10262/comments",
        json={"body": "x"},
        headers=stack.write_headers("readonly"),
    )

    anonymous, denied = stack.audit_rows()[1], stack.audit_rows()[0]
    assert (anonymous["actor"], anonymous["outcome"], anonymous["status_code"]) == ("anonymous", "denied", 401)
    assert (denied["actor"], denied["outcome"], denied["status_code"]) == ("rlee", "denied", 403)
    assert denied["detail"]["problem"] == "insufficient-scope"


def test_an_agent_write_records_both_actor_and_agent(stack: Stack) -> None:
    stack.escalate("CS-10262", agent="support-copilot")

    row = stack.audit_rows()[0]
    assert row["actor"] == "jdoe"
    assert row["agent"] == "support-copilot"
    assert row["action"] == "escalate_case"
    assert row["resource_type"] == "case"
    assert row["resource_id"] == "CS-10262"
    assert row["detail"]["event_id"].startswith("evt_")


def test_audit_rows_never_hold_tokens_bodies_or_free_text(stack: Stack) -> None:
    token = stack.token()
    stack.api.post(
        "/v1/cases/CS-10262/comments",
        json={"body": "Customer SSN is 123-45-6789"},
        headers={**stack.write_headers(), "Authorization": f"Bearer {token}"},
    )

    dump = str(stack.audit_rows())
    assert token not in dump
    assert "123-45-6789" not in dump
    assert "SSN" not in dump


def test_correlation_ids_link_the_response_the_log_and_the_audit_row(stack: Stack) -> None:
    response = stack.api.get(
        "/v1/customers/ACC-007",
        headers={**stack.auth(), "X-Correlation-Id": "client-corr-00000001"},
    )

    assert response.headers["x-correlation-id"] == "client-corr-00000001"
    assert response.json()["id"] == "ACC-007"
    assert stack.audit_rows()[0]["correlation_id"] == "client-corr-00000001"


@pytest.mark.parametrize("bad", ["short", "has spaces", "x" * 65, "../etc/passwd"])
def test_a_malformed_correlation_id_is_replaced_not_echoed(stack: Stack, bad: str) -> None:
    response = stack.api.get(
        "/v1/customers/ACC-007",
        headers={**stack.auth(), "X-Correlation-Id": bad},
    )

    cid = response.headers["x-correlation-id"]
    assert cid != bad
    assert len(cid) >= 8
    assert stack.audit_rows()[0]["correlation_id"] == cid
