"""GET /v1/customers/{customer_id}: aggregation, field-level authorisation, partial failure."""

import json
from datetime import timedelta

import httpx

from tests.harness import Stack, running_stack

PROBLEM = "https://problems.support-platform.example/"


def get(stack: Stack, customer_id: str, persona: str = "support") -> httpx.Response:
    return stack.api.get(f"/v1/customers/{customer_id}", headers=stack.auth(persona))


# ----- Aggregation -------------------------------------------------------------------


def test_the_view_combines_entitlement_and_usage(stack: Stack) -> None:
    body = get(stack, "ACC-077").json()

    assert body["id"] == "ACC-077"
    assert body["name"] == "Acme Corp"
    assert body["entitlement"]["support_tier"] == "platinum"
    assert body["entitlement"]["renewal_date"] == "2027-01-15"
    assert body["entitlement"]["days_to_renewal"] == 49
    assert body["usage"]["month"] == "2026-10"
    assert body["degraded"] is False
    assert body["degraded_reasons"] == []


def test_the_xml_feed_wins_over_the_stale_csv_row(stack: Stack) -> None:
    # The CSV export lists this account as "ACC-7", Gold, ending 2026-12-01.
    entitlement = get(stack, "ACC-007").json()["entitlement"]

    assert entitlement["support_tier"] == "platinum"
    assert entitlement["renewal_date"] == "2027-01-15"


def test_usage_reports_the_latest_month_and_the_change_on_the_month_before(stack: Stack) -> None:
    usage = get(stack, "ACC-007").json()["usage"]

    assert usage == {
        "month": "2026-10", "protected_tb": 425.1, "api_calls": 1287004, "active_users": 91,
        "api_calls_change_pct": 7.0, "active_users_change_pct": 4.6,   # vs 1203331 calls, 87 users
    }


def test_a_single_month_of_usage_has_no_change_figures(stack: Stack) -> None:
    usage = get(stack, "ACC-008").json()["usage"]

    assert usage["api_calls_change_pct"] is None
    assert usage["active_users_change_pct"] is None


def test_a_customer_with_no_usage_is_complete_not_degraded(stack: Stack) -> None:
    body = get(stack, "ACC-011").json()

    assert body["usage"] is None
    assert body["degraded"] is False   # nothing failed: there is simply no usage


def test_a_lapsed_contract_has_negative_days_to_renewal(stack: Stack) -> None:
    assert get(stack, "ACC-008").json()["entitlement"]["days_to_renewal"] == -10


def test_an_unknown_customer_is_404(stack: Stack) -> None:
    response = get(stack, "ACC-999")

    assert response.status_code == 404
    assert response.json()["type"] == PROBLEM + "not-found"


def test_the_unusable_csv_row_does_not_become_a_customer(stack: Stack) -> None:
    assert get(stack, "ACC-015").status_code == 404


def test_only_the_canonical_id_format_is_accepted(stack: Stack) -> None:
    # "ACC-7" is how one upstream spells it; the API has one spelling.
    response = get(stack, "ACC-7")

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "path.customer_id"


# ----- Field-level authorisation -----------------------------------------------------


def test_arr_is_returned_to_a_caller_with_finance_read(stack: Stack) -> None:
    body = get(stack, "ACC-077", "finance").json()

    assert body["entitlement"]["arr_usd"] == 480000
    assert body["redacted_fields"] == []


def test_arr_is_withheld_without_finance_read_and_the_response_says_so(stack: Stack) -> None:
    response = get(stack, "ACC-077", "support")

    assert response.status_code == 200
    assert "arr_usd" not in response.json()["entitlement"]
    assert response.json()["redacted_fields"] == ["entitlement.arr_usd"]
    # Not present anywhere in the raw response either, under any name.
    assert "480000" not in response.text


def test_whether_arr_was_disclosed_is_audited(stack: Stack) -> None:
    get(stack, "ACC-077", "support")
    get(stack, "ACC-077", "finance")

    finance_row, support_row = stack.audit_rows()[:2]
    assert (finance_row["actor"], finance_row["detail"]["arr_disclosed"]) == ("fchen", True)
    assert (support_row["actor"], support_row["detail"]["arr_disclosed"]) == ("jdoe", False)
    assert "480000" not in json.dumps(stack.audit_rows())   # the value itself is never audited


def test_responses_are_not_cacheable(stack: Stack) -> None:
    # The body depends on the caller's scopes, so a shared cache must never store it.
    assert get(stack, "ACC-077", "finance").headers["cache-control"] == "no-store"


# ----- Partial failure -----------------------------------------------------------------


def test_with_the_usage_warehouse_down_the_rest_is_returned_and_flagged(stack: Stack) -> None:
    stack.set_fault("usage-warehouse", "error")

    response = get(stack, "ACC-077")

    assert response.status_code == 200
    body = response.json()
    assert body["usage"] is None
    assert body["degraded"] is True
    assert body["degraded_reasons"] == ["usage_unavailable"]
    assert body["entitlement"]["support_tier"] == "platinum"   # the part that worked is intact


def test_a_usage_answer_in_an_unexpected_shape_degrades_too(stack: Stack) -> None:
    def garbage(request: httpx.Request) -> httpx.Response | None:
        if "usage-warehouse" in request.url.path:
            return httpx.Response(200, json={"unexpected": True})
        return None

    stack.upstream.override = garbage

    body = get(stack, "ACC-077").json()

    assert body["usage"] is None
    assert body["degraded_reasons"] == ["usage_unavailable"]


def test_a_hanging_usage_warehouse_cannot_hold_the_response_past_its_budget(tmp_path) -> None:
    with running_stack(tmp_path, enrichment_budget_seconds=0.05) as stack:
        stack.set_fault("usage-warehouse", "slow", latency_ms=5_000)

        response = get(stack, "ACC-077")

        assert response.status_code == 200
        assert response.json()["degraded_reasons"] == ["usage_unavailable"]
        assert response.elapsed.total_seconds() < 2


def test_without_entitlement_data_there_is_no_customer_to_return(stack: Stack) -> None:
    stack.set_fault("entitlement-system", "error")

    response = get(stack, "ACC-077")

    assert response.status_code == 503
    body = response.json()
    assert body["type"] == PROBLEM + "upstream-unavailable"
    assert body["upstream"] == "entitlement_system"
    assert response.headers["retry-after"] == str(body["retry_after_seconds"])


def test_a_failed_entitlement_refresh_serves_the_last_copy_marked_stale(stack: Stack) -> None:
    fresh = get(stack, "ACC-077").json()
    stack.set_fault("entitlement-system", "error")
    stack.clock.advance(timedelta(seconds=61))   # past the cache TTL

    stale = get(stack, "ACC-077").json()

    assert stale["degraded"] is True
    assert stale["degraded_reasons"] == ["entitlement_stale"]
    assert stale["entitlement"]["as_of"] == fresh["entitlement"]["as_of"]   # shows how old it is
    assert stale["entitlement"]["support_tier"] == "platinum"


def test_both_degradations_can_be_reported_together(stack: Stack) -> None:
    get(stack, "ACC-077")
    stack.set_fault("entitlement-system", "error")
    stack.set_fault("usage-warehouse", "error")
    stack.clock.advance(timedelta(seconds=61))

    body = get(stack, "ACC-077").json()

    assert body["degraded_reasons"] == ["usage_unavailable", "entitlement_stale"]


def test_a_transient_usage_failure_is_retried_and_invisible_to_the_caller(stack: Stack) -> None:
    stack.set_fault("usage-warehouse", "flaky", fail_count=2)

    body = get(stack, "ACC-077").json()

    assert body["degraded"] is False
    assert stack.upstream_requests("usage-warehouse") == 3


def test_the_usage_query_binds_the_account_id_as_a_parameter(stack: Stack) -> None:
    get(stack, "ACC-077")

    sent = json.loads(stack.upstream.to("/usage-warehouse/queries")[0].content)
    assert sent["params"] == ["ACC-077"]
    assert "ACC-077" not in sent["sql"]
