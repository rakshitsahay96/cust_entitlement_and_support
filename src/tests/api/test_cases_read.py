"""GET /v1/cases (search) and GET /v1/cases/{case_id}."""

from datetime import timedelta

import httpx
import pytest

from platform_api.clock import utc_iso
from tests.harness import ANCHOR, Stack

PROBLEM = "https://problems.support-platform.example/"
UNRESOLVED = ["open", "in_progress", "escalated"]

# "Which Platinum customers have P1 cases open for more than 48 hours and a
# renewal in the next 90 days?" expressed as filters, at the fixture anchor time.
SAMPLE_QUESTION = {
    "priority": "P1",
    "support_tier": "platinum",
    "status": UNRESOLVED,
    "opened_before": utc_iso(ANCHOR - timedelta(hours=48)),
    "renewal_from": ANCHOR.date().isoformat(),
    "renewal_to": (ANCHOR.date() + timedelta(days=90)).isoformat(),
}
SAMPLE_ANSWER = {"CS-10231", "CS-10240", "CS-10255", "CS-10262", "CS-10270"}


def search(stack: Stack, **params) -> httpx.Response:
    return stack.api.get("/v1/cases", params=params, headers=stack.auth())


def ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [case["id"] for case in response.json()["data"]]


def all_pages(stack: Stack, **params) -> list[str]:
    found: list[str] = []
    cursor = None
    for _ in range(100):
        response = search(stack, **params, **({"cursor": cursor} if cursor else {}))
        found.extend(ids(response))
        cursor = response.json()["page"]["next_cursor"]
        if cursor is None:
            return found
    raise AssertionError("pagination did not terminate")


# ----- The sample question ----------------------------------------------------------------


def test_the_sample_question_returns_exactly_the_matching_cases(stack: Stack) -> None:
    assert set(ids(search(stack, **SAMPLE_QUESTION))) == SAMPLE_ANSWER


def test_the_answer_carries_the_customer_names_the_question_asks_for(stack: Stack) -> None:
    data = search(stack, **SAMPLE_QUESTION).json()["data"]

    assert {case["customer"]["name"] for case in data} == {
        "Globex Corporation", "Acme Corp", "Northwind Traders", "Contoso Ltd",
    }
    assert all(case["customer"]["support_tier"] == "platinum" for case in data)


# Each near miss fails exactly one condition. Relaxing only that condition must bring it in.
NEAR_MISSES = [
    ("CS-10263", "opened 47h ago", {"opened_before": utc_iso(ANCHOR - timedelta(hours=46))}),
    ("CS-10271", "renewal in 91 days", {"renewal_to": (ANCHOR.date() + timedelta(days=91)).isoformat()}),
    ("CS-10272", "gold customer", {"support_tier": ["platinum", "gold"]}),
    ("CS-10273", "priority P2", {"priority": ["P1", "P2"]}),
    ("CS-10274", "resolved", {"status": [*UNRESOLVED, "resolved"]}),
    ("CS-10276", "closed", {"status": [*UNRESOLVED, "closed"]}),
    ("CS-10277", "contract lapsed 10 days ago", {"renewal_from": (ANCHOR.date() - timedelta(days=10)).isoformat()}),
]


@pytest.mark.parametrize(("case_id", "why", "relaxed"), NEAR_MISSES, ids=[m[1] for m in NEAR_MISSES])
def test_a_near_miss_is_excluded_for_exactly_one_reason(
    stack: Stack, case_id: str, why: str, relaxed: dict
) -> None:
    assert case_id not in ids(search(stack, **SAMPLE_QUESTION))
    assert case_id in ids(search(stack, **{**SAMPLE_QUESTION, **relaxed}))


def test_the_customer_known_as_acc_7_in_the_csv_is_found_as_platinum(stack: Stack) -> None:
    # CS-10231 belongs to ACC-007. Only the ID normalisation plus the XML override
    # make it a Platinum match; with either missing it silently drops out.
    case = next(c for c in search(stack, **SAMPLE_QUESTION).json()["data"] if c["id"] == "CS-10231")

    assert case["account_id"] == "ACC-007"
    assert case["customer"] == {"name": "Globex Corporation", "support_tier": "platinum", "renewal_date": "2027-01-15"}


# ----- Filters ---------------------------------------------------------------------------


def test_statuses_are_normalised_before_filtering(stack: Stack) -> None:
    # Upstream spells this status both "in_progress" and "In Progress".
    data = search(stack, status="in_progress", limit=100).json()["data"]

    assert "CS-10240" in [case["id"] for case in data]   # "In Progress" upstream
    assert {case["status"] for case in data} == {"in_progress"}


def test_every_case_uses_only_the_documented_enums(stack: Stack) -> None:
    data = search(stack, limit=100).json()["data"]

    assert len(data) == 42
    assert {case["status"] for case in data} <= {"open", "in_progress", "escalated", "resolved", "closed"}
    assert {case["priority"] for case in data} <= {"P1", "P2", "P3", "P4"}
    assert all(case["account_id"].startswith("ACC-") and len(case["account_id"]) >= 7 for case in data)


def test_repeated_parameters_are_combined_with_or_and_different_filters_with_and(stack: Stack) -> None:
    data = search(stack, priority=["P1", "P2"], status="open", limit=100).json()["data"]

    assert {case["priority"] for case in data} == {"P1", "P2"}
    assert {case["status"] for case in data} == {"open"}


def test_filter_by_account(stack: Stack) -> None:
    data = search(stack, account_id="ACC-001", limit=100).json()["data"]

    assert data and {case["account_id"] for case in data} == {"ACC-001"}


def test_opened_before_and_after_are_exclusive(stack: Stack) -> None:
    opened_at = utc_iso(ANCHOR - timedelta(hours=49))   # CS-10262 was opened exactly then

    assert "CS-10262" not in ids(search(stack, opened_before=opened_at, limit=100))
    assert "CS-10262" not in ids(search(stack, opened_after=opened_at, limit=100))
    assert "CS-10262" in ids(search(stack, opened_before=utc_iso(ANCHOR - timedelta(hours=49) + timedelta(seconds=1)), limit=100))


def test_a_timestamp_with_an_offset_is_compared_as_the_same_instant(stack: Stack) -> None:
    utc = ids(search(stack, opened_before="2026-11-25T12:00:00Z", limit=100))
    offset = ids(search(stack, opened_before="2026-11-25T17:30:00+05:30", limit=100))

    assert utc == offset


def test_renewal_bounds_are_inclusive(stack: Stack) -> None:
    # ACC-002 renews on 2027-02-20.
    on_the_day = search(stack, account_id="ACC-002", renewal_from="2027-02-20", renewal_to="2027-02-20")
    day_after = search(stack, account_id="ACC-002", renewal_from="2027-02-21")

    assert ids(on_the_day)
    assert ids(day_after) == []


def test_a_search_result_is_a_summary_without_comment_text(stack: Stack) -> None:
    case = search(stack, account_id="ACC-007", limit=100).json()["data"][0]

    assert "comments" not in case
    assert isinstance(case["comment_count"], int)


def test_no_match_is_an_empty_page_not_an_error(stack: Stack) -> None:
    body = search(stack, account_id="ACC-999").json()

    assert body["data"] == []
    assert body["page"]["next_cursor"] is None


# ----- Sorting and pagination -----------------------------------------------------------


def test_the_default_order_is_newest_first(stack: Stack) -> None:
    opened = [case["opened_at"] for case in search(stack, limit=100).json()["data"]]

    assert opened == sorted(opened, reverse=True)


def test_sort_by_priority_puts_p1_first(stack: Stack) -> None:
    priorities = [case["priority"] for case in search(stack, sort="priority", limit=100).json()["data"]]

    assert priorities == sorted(priorities)
    assert priorities[0] == "P1" and priorities[-1] == "P4"


@pytest.mark.parametrize("sort", ["opened_at", "-opened_at", "priority", "-priority"])
def test_paging_returns_every_case_once_in_the_same_order_as_one_big_page(stack: Stack, sort: str) -> None:
    paged = all_pages(stack, sort=sort, limit=5)

    assert len(paged) == 42
    assert paged == ids(search(stack, sort=sort, limit=100))


def test_the_page_size_is_respected_and_defaults_to_20(stack: Stack) -> None:
    assert len(ids(search(stack))) == 20
    assert len(ids(search(stack, limit=7))) == 7
    assert search(stack, limit=7).json()["page"]["limit"] == 7


def test_paging_works_together_with_filters(stack: Stack) -> None:
    assert set(all_pages(stack, **SAMPLE_QUESTION, limit=2)) == SAMPLE_ANSWER


def test_a_cursor_cannot_be_reused_with_different_filters(stack: Stack) -> None:
    cursor = search(stack, limit=5).json()["page"]["next_cursor"]

    response = search(stack, limit=5, cursor=cursor, priority="P1")

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "query.cursor"


# ----- Validation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"limit": 0}, "query.limit"),
        ({"limit": 101}, "query.limit"),
        ({"limit": "ten"}, "query.limit"),
        ({"priority": "P0"}, "query.priority"),
        ({"status": "pending"}, "query.status"),
        ({"support_tier": "Platinum"}, "query.support_tier"),   # enums are lower-case
        ({"account_id": "ACC-7"}, "query.account_id"),
        ({"sort": "subject"}, "query.sort"),
        ({"opened_before": "yesterday"}, "query.opened_before"),
        ({"opened_before": "2026-11-25T12:00:00"}, "query.opened_before"),   # no UTC offset
        ({"renewal_to": "2027-13-01"}, "query.renewal_to"),
        ({"cursor": "garbage"}, "query.cursor"),
        ({"cursor": "x" * 600}, "query.cursor"),
        ({"prioritty": "P1"}, "query.prioritty"),                 # misspelt filter
        ({"open_longer_than_hours": 48}, "query.open_longer_than_hours"),
    ],
)
def test_invalid_search_input_is_rejected_naming_the_field(stack: Stack, params: dict, field: str) -> None:
    response = search(stack, **params)

    assert response.status_code == 400
    body = response.json()
    assert body["type"] == PROBLEM + "validation-error"
    assert field in [error["field"] for error in body["errors"]]


def test_a_misspelt_filter_is_refused_rather_than_silently_ignored(stack: Stack) -> None:
    # Ignoring it would return all 42 cases as if they were the answer to the question asked.
    response = search(stack, prioritty="P1")

    assert response.status_code == 400
    assert stack.upstream.to("/case-system") == []


def test_all_invalid_inputs_are_reported_together(stack: Stack) -> None:
    response = search(stack, limit=1000, priority="P9")

    assert {error["field"] for error in response.json()["errors"]} == {"query.limit", "query.priority"}
    assert response.json()["detail"] == "2 inputs are invalid."


def test_a_validation_error_does_not_echo_the_rejected_value(stack: Stack) -> None:
    response = search(stack, account_id="<script>alert(1)</script>")

    assert response.status_code == 400
    assert "<script>" not in response.text


# ----- Partial failure -------------------------------------------------------------------


def test_with_entitlements_down_cases_are_still_listed_without_customer_data(stack: Stack) -> None:
    stack.set_fault("entitlement-system", "error")

    body = search(stack, priority="P1").json()

    assert body["data"]
    assert body["degraded"] is True
    assert body["degraded_reasons"] == ["entitlement_unavailable"]
    assert all(case["customer"] is None for case in body["data"])


def test_with_entitlements_down_a_search_that_filters_on_them_fails_rather_than_guessing(stack: Stack) -> None:
    # Returning "no platinum cases" here would be a wrong answer that looks right.
    stack.set_fault("entitlement-system", "error")

    response = search(stack, support_tier="platinum")

    assert response.status_code == 503
    assert response.json()["upstream"] == "entitlement_system"


def test_stale_entitlements_are_used_and_flagged(stack: Stack) -> None:
    search(stack, **SAMPLE_QUESTION)
    stack.set_fault("entitlement-system", "error")
    stack.clock.advance(timedelta(seconds=61))

    response = search(stack, priority="P1", support_tier="platinum")

    assert response.status_code == 200
    assert response.json()["degraded_reasons"] == ["entitlement_stale"]


def test_the_case_system_being_down_is_503_naming_it(stack: Stack) -> None:
    stack.set_fault("case-system", "error")

    response = search(stack)

    assert response.status_code == 503
    assert response.json()["type"] == PROBLEM + "upstream-unavailable"
    assert response.json()["upstream"] == "case_system"


def test_one_malformed_upstream_record_does_not_hide_the_others(stack: Stack) -> None:
    stack.mock.cases["CS-BROKEN"] = {"id": "CS-BROKEN", "Status": "???", "version": 1}

    found = ids(search(stack, limit=100))

    assert len(found) == 42
    assert "CS-BROKEN" not in found


# ----- Single case -----------------------------------------------------------------------


def test_a_case_is_returned_with_its_comments_and_an_etag(stack: Stack) -> None:
    response = stack.api.get("/v1/cases/CS-10231", headers=stack.auth())

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "CS-10231"
    assert body["status"] == "open"
    assert body["comment_count"] == len(body["comments"]) == 2
    assert set(body["comments"][0]) == {"id", "author", "body", "created_at"}
    assert body["escalation"] is None
    assert response.headers["etag"].startswith('"') and response.headers["etag"].endswith('"')


def test_an_escalated_case_shows_who_escalated_it_and_why(stack: Stack) -> None:
    escalation = stack.api.get("/v1/cases/CS-10255", headers=stack.auth()).json()["escalation"]

    assert set(escalation) == {"escalated_at", "escalated_by", "reason_code", "justification"}


def test_if_none_match_with_the_current_etag_is_304_with_no_body(stack: Stack) -> None:
    etag = stack.etag("CS-10231")

    response = stack.api.get("/v1/cases/CS-10231", headers={**stack.auth(), "If-None-Match": etag})

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["etag"] == etag


def test_the_etag_changes_when_the_case_changes(stack: Stack) -> None:
    before = stack.etag("CS-10231")
    stack.api.post("/v1/cases/CS-10231/comments", json={"body": "An update."}, headers=stack.write_headers())

    after = stack.api.get("/v1/cases/CS-10231", headers={**stack.auth(), "If-None-Match": before})

    assert after.status_code == 200
    assert after.headers["etag"] != before


def test_etags_of_different_cases_differ(stack: Stack) -> None:
    assert stack.etag("CS-10231") != stack.etag("CS-10240")


def test_an_unknown_case_is_404_and_a_malformed_id_is_400(stack: Stack) -> None:
    assert stack.api.get("/v1/cases/CS-99999", headers=stack.auth()).status_code == 404
    assert stack.api.get("/v1/cases/10231", headers=stack.auth()).status_code == 400


def test_a_case_is_still_readable_with_entitlements_down(stack: Stack) -> None:
    stack.set_fault("entitlement-system", "error")

    response = stack.api.get("/v1/cases/CS-10231", headers=stack.auth())

    assert response.status_code == 200
    assert response.json()["customer"] is None
