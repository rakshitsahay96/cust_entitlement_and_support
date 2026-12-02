"""Sorting and cursor pagination."""

import base64
import json
from datetime import timedelta

import pytest

from platform_api.errors import ProblemError
from platform_api.pagination import (
    SORT_ORDERS,
    decode_cursor,
    encode_cursor,
    paginate,
    search_fingerprint,
    sort_key,
)
from platform_api.upstreams.cases import CaseRecord
from tests.harness import ANCHOR


def case(case_id: str, priority: str, hours_old: int) -> CaseRecord:
    return CaseRecord(
        id=case_id, account_id="ACC-001", subject="s", priority=priority, status="open",
        opened_at=ANCHOR - timedelta(hours=hours_old), comments=(), escalation=None, version=1,
    )


CASES = [
    case("CS-1", "P2", 10),
    case("CS-2", "P1", 5),
    case("CS-3", "P1", 50),
    case("CS-4", "P3", 1),
    case("CS-5", "P2", 10),   # same priority and time as CS-1: the ID breaks the tie
]


def ids(sort: str) -> list[str]:
    page, _ = paginate(CASES, sort, limit=10, after=None)
    return [c.id for c in page]


def test_sort_orders() -> None:
    assert ids("opened_at") == ["CS-3", "CS-1", "CS-5", "CS-2", "CS-4"]      # oldest first
    assert ids("-opened_at") == ["CS-4", "CS-2", "CS-1", "CS-5", "CS-3"]     # newest first
    assert ids("priority") == ["CS-3", "CS-2", "CS-1", "CS-5", "CS-4"]       # P1 first, oldest first within
    assert ids("-priority") == ["CS-4", "CS-1", "CS-5", "CS-3", "CS-2"]


@pytest.mark.parametrize("sort", SORT_ORDERS)
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_paging_visits_every_case_exactly_once_in_order(sort: str, limit: int) -> None:
    seen: list[str] = []
    after = None
    while True:
        page, after = paginate(CASES, sort, limit, after)
        seen.extend(c.id for c in page)
        if after is None:
            break

    assert seen == ids(sort)


def test_the_last_page_has_no_next_key_even_when_exactly_full() -> None:
    page, next_key = paginate(CASES, "opened_at", limit=5, after=None)

    assert len(page) == 5
    assert next_key is None


def test_a_case_added_between_pages_does_not_shift_or_repeat_results() -> None:
    first, after = paginate(CASES, "opened_at", 2, None)
    # A case that sorts before the cursor appears while the client is paging.
    grown = [*CASES, case("CS-0", "P1", 500)]
    second, _ = paginate(grown, "opened_at", 2, after)

    assert [c.id for c in first] == ["CS-3", "CS-1"]
    assert [c.id for c in second] == ["CS-5", "CS-2"]   # with an offset it would repeat CS-1


def test_cursor_round_trip() -> None:
    fingerprint = search_fingerprint({"priority": ["P1"]}, "priority")
    key = sort_key(CASES[0], "priority")

    assert decode_cursor(encode_cursor(key, fingerprint), fingerprint, "priority") == key


def test_a_cursor_from_a_different_search_is_rejected() -> None:
    cursor = encode_cursor(sort_key(CASES[0], "opened_at"), search_fingerprint({"priority": ["P1"]}, "opened_at"))

    with pytest.raises(ProblemError) as raised:
        decode_cursor(cursor, search_fingerprint({"priority": ["P2"]}, "opened_at"), "opened_at")
    assert raised.value.status == 400


def forged(payload: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64-!!!",
        forged("a string"),
        forged({"k": [1, "CS-1"]}),                          # no fingerprint
        forged({"k": "CS-1", "f": "FP"}),                    # key is not a list
        forged({"k": [1, 2, 3, "CS-1"], "f": "FP"}),         # wrong length
        forged({"k": ["x", "CS-1"], "f": "FP"}),             # wrong types: would break comparison
        forged({"k": [True, "CS-1"], "f": "FP"}),            # bool is not accepted as an int
        forged({"k": [1, {"$gt": ""}], "f": "FP"}),
    ],
)
def test_malformed_or_forged_cursors_are_a_validation_error_not_a_crash(cursor: str) -> None:
    with pytest.raises(ProblemError) as raised:
        decode_cursor(cursor, "FP", "opened_at")

    assert raised.value.slug == "validation-error"
    assert raised.value.extensions["errors"][0]["field"] == "query.cursor"
