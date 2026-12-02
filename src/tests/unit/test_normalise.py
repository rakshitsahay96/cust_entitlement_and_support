"""Upstream spellings are mapped to the API's vocabulary, and anything else is refused."""

import pytest

from platform_api.normalise import (
    normalise_account_id,
    normalise_priority,
    normalise_status,
    normalise_tier,
)
from platform_api.upstreams.cases import normalise_case


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ACC-7", "ACC-007"),       # CSV export drops the zero padding
        ("ACC-77", "ACC-077"),
        ("ACC-007", "ACC-007"),
        ("acc-07", "ACC-007"),
        (" ACC-1234 ", "ACC-1234"),
    ],
)
def test_account_ids_are_zero_padded_to_one_canonical_form(raw: str, expected: str) -> None:
    assert normalise_account_id(raw) == expected


def test_acc_7_and_acc_77_stay_different_accounts() -> None:
    # The obvious bug: stripping zeros or padding carelessly could merge these two.
    assert normalise_account_id("ACC-7") != normalise_account_id("ACC-77")


@pytest.mark.parametrize("raw", ["", "7", "ACC-", "ACC-12x", "ACCT-7", "ACC-1234567", "ACC-7; DROP TABLE"])
def test_malformed_account_ids_are_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        normalise_account_id(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("open", "open"),
        ("Open", "open"),
        ("In Progress", "in_progress"),
        ("in_progress", "in_progress"),
        ("IN-PROGRESS", "in_progress"),
        (" Escalated ", "escalated"),
        ("Resolved", "resolved"),
        ("closed", "closed"),
    ],
)
def test_status_spellings_map_to_one_enum(raw: str, expected: str) -> None:
    assert normalise_status(raw) == expected


def test_unknown_values_are_refused_not_guessed() -> None:
    with pytest.raises(ValueError):
        normalise_status("pending customer")
    with pytest.raises(ValueError):
        normalise_priority("P5")
    with pytest.raises(ValueError):
        normalise_tier("diamond")


def test_tier_and_priority_casing() -> None:
    assert normalise_tier("Platinum") == "platinum"
    assert normalise_tier("silver") == "silver"
    assert normalise_priority("p1") == "P1"


def test_a_case_record_is_mapped_from_the_upstream_shape() -> None:
    case = normalise_case({
        "id": "CS-10231",
        "accountId": "ACC-7",
        "priority": "P1",
        "Status": "In Progress",
        "openedAt": "2026-11-18T08:15:00Z",
        "subject": "Backup job failing",
        "Comments": [{"author": "jdoe", "body": "Investigating", "at": "2026-11-18T09:00:00Z"}],
        "version": 4,
    })

    assert case.account_id == "ACC-007"
    assert case.status == "in_progress"
    assert case.opened_at.isoformat() == "2026-11-18T08:15:00+00:00"
    assert case.comments[0].author == "jdoe"
    assert case.escalation is None
    assert case.version == 4


@pytest.mark.parametrize(
    "broken",
    [
        {"id": "CS-1"},                                                    # fields missing
        {"id": "CS-1", "accountId": "ACC-7", "priority": "P9", "Status": "open",
         "openedAt": "2026-11-18T08:15:00Z", "subject": "x"},              # unknown priority
        {"id": "CS-1", "accountId": "ACC-7", "priority": "P1", "Status": "open",
         "openedAt": "yesterday", "subject": "x"},                         # unparseable date
    ],
)
def test_a_malformed_case_record_raises_value_error(broken: dict) -> None:
    with pytest.raises(ValueError):
        normalise_case(broken)
