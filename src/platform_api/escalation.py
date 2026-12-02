"""Business rules for escalating a case. Pure functions: no I/O, easy to test.

Rule 1 (state):       only an `open` or `in_progress` case can be escalated.
Rule 2 (entitlement): who may escalate depends on priority and support tier.

    P1, P2   any tier
    P3       platinum and gold only
    P4       never

The two rules are separate functions because only the second needs entitlement
data, and for P1, P2 and P4 it does not need it either (see `needs_entitlement`).
A P1 can therefore still be escalated while the entitlement system is down.
"""

from platform_api.errors import ProblemError
from platform_api.normalise import SUPPORT_TIERS
from platform_api.upstreams.cases import CaseRecord
from platform_api.upstreams.entitlements import EntitlementRecord

ESCALATABLE_STATUSES = frozenset({"open", "in_progress"})

ELIGIBLE_TIERS_BY_PRIORITY: dict[str, frozenset[str]] = {
    "P1": frozenset(SUPPORT_TIERS),
    "P2": frozenset(SUPPORT_TIERS),
    "P3": frozenset({"platinum", "gold"}),
    "P4": frozenset(),
}


def check_state(case: CaseRecord) -> None:
    """Rule 1. Raises a 409 problem if the case is not in an escalatable status."""
    if case.status == "escalated":
        raise ProblemError("case-not-escalatable", f"Case {case.id} is already escalated.")
    if case.status not in ESCALATABLE_STATUSES:
        raise ProblemError(
            "case-not-escalatable",
            f"Case {case.id} is {case.status}; only open or in_progress cases can be escalated.",
        )


def needs_entitlement(case: CaseRecord) -> bool:
    """True when rule 2 for this priority depends on the customer's tier."""
    eligible = ELIGIBLE_TIERS_BY_PRIORITY[case.priority]
    return 0 < len(eligible) < len(SUPPORT_TIERS)


def check_entitlement(case: CaseRecord, entitlement: EntitlementRecord | None) -> None:
    """Rule 2. Raises a 422 problem if priority and tier do not allow escalation."""
    eligible = ELIGIBLE_TIERS_BY_PRIORITY[case.priority]
    if not eligible:
        raise ProblemError("escalation-not-permitted", f"{case.priority} cases cannot be escalated.")
    if not needs_entitlement(case):
        return

    allowed = " and ".join(tier for tier in SUPPORT_TIERS if tier in eligible)
    if entitlement is None:
        # Fail closed: without a known tier the rule cannot be shown to pass.
        raise ProblemError(
            "escalation-not-permitted",
            f"{case.priority} cases can be escalated only for {allowed} customers;"
            " this customer has no entitlement record.",
        )
    if entitlement.support_tier not in eligible:
        raise ProblemError(
            "escalation-not-permitted",
            f"{case.priority} cases can be escalated only for {allowed} customers;"
            f" this customer is {entitlement.support_tier}.",
        )


def check_escalation(case: CaseRecord, entitlement: EntitlementRecord | None) -> None:
    """Both rules, in order."""
    check_state(case)
    check_entitlement(case, entitlement)
