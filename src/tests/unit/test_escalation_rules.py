"""The escalation business rules, as a table."""

from datetime import date

import pytest

from platform_api.errors import ProblemError
from platform_api.escalation import check_entitlement, check_escalation, check_state, needs_entitlement
from platform_api.upstreams.cases import CaseRecord
from platform_api.upstreams.entitlements import EntitlementRecord
from tests.harness import ANCHOR


def case(priority: str = "P1", status: str = "open") -> CaseRecord:
    return CaseRecord(
        id="CS-1", account_id="ACC-001", subject="s", priority=priority, status=status,
        opened_at=ANCHOR, comments=(), escalation=None, version=1,
    )


def customer(tier: str) -> EntitlementRecord:
    return EntitlementRecord("ACC-001", "Test Customer", tier, date(2027, 1, 1), 1000)


@pytest.mark.parametrize("status", ["open", "in_progress"])
def test_open_and_in_progress_cases_can_be_escalated(status: str) -> None:
    check_state(case(status=status))


@pytest.mark.parametrize("status", ["escalated", "resolved", "closed"])
def test_other_statuses_are_a_conflict(status: str) -> None:
    with pytest.raises(ProblemError) as raised:
        check_state(case(status=status))

    assert raised.value.slug == "case-not-escalatable"
    assert raised.value.status == 409


# priority, tier, allowed
RULES = [
    ("P1", "platinum", True), ("P1", "gold", True), ("P1", "silver", True), ("P1", "bronze", True),
    ("P2", "platinum", True), ("P2", "gold", True), ("P2", "silver", True), ("P2", "bronze", True),
    ("P3", "platinum", True), ("P3", "gold", True), ("P3", "silver", False), ("P3", "bronze", False),
    ("P4", "platinum", False), ("P4", "gold", False), ("P4", "silver", False), ("P4", "bronze", False),
]


@pytest.mark.parametrize(("priority", "tier", "allowed"), RULES)
def test_priority_and_tier_decide_whether_escalation_is_permitted(
    priority: str, tier: str, allowed: bool
) -> None:
    if allowed:
        check_entitlement(case(priority), customer(tier))
        return

    with pytest.raises(ProblemError) as raised:
        check_entitlement(case(priority), customer(tier))
    assert raised.value.slug == "escalation-not-permitted"
    assert raised.value.status == 422


def test_p3_with_no_entitlement_record_fails_closed() -> None:
    with pytest.raises(ProblemError) as raised:
        check_entitlement(case("P3"), None)

    assert raised.value.slug == "escalation-not-permitted"


def test_p1_does_not_need_entitlement_data_at_all() -> None:
    # So a P1 can be escalated while the entitlement system is down.
    assert needs_entitlement(case("P1")) is False
    assert needs_entitlement(case("P3")) is True
    check_entitlement(case("P1"), None)


def test_the_state_rule_is_reported_before_the_entitlement_rule() -> None:
    # A closed P4: both rules fail. The caller is told the more fundamental one.
    with pytest.raises(ProblemError) as raised:
        check_escalation(case("P4", "closed"), customer("bronze"))

    assert raised.value.slug == "case-not-escalatable"
