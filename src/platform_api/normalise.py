"""The API's vocabulary, and the rules that map upstream spellings onto it.

The upstream systems disagree with each other and with themselves:

    account IDs   "ACC-007" in cases and the XML feed, "ACC-7" / "ACC-77" in the CSV export
    statuses      "open", "Open", "In Progress", "in_progress"
    tiers         "Platinum", "silver"

Each function returns the canonical value or raises ValueError. Callers decide
what a bad value means (skip the record, or fail the request); nothing is guessed.
"""

import re

SUPPORT_TIERS = ("platinum", "gold", "silver", "bronze")
PRIORITIES = ("P1", "P2", "P3", "P4")
CASE_STATUSES = ("open", "in_progress", "escalated", "resolved", "closed")
ESCALATION_REASONS = (
    "sla_breach",
    "business_impact",
    "customer_request",
    "executive_request",
    "security_incident",
)

# Canonical formats, as published in the API contract.
ACCOUNT_ID_PATTERN = r"^ACC-\d{3,6}$"
CASE_ID_PATTERN = r"^CS-\d{1,10}$"

_UPSTREAM_ACCOUNT_ID = re.compile(r"ACC-0*(\d{1,6})", re.IGNORECASE)


def normalise_account_id(raw: str) -> str:
    """ "ACC-7", "acc-007" and "ACC-07" are all the account "ACC-007"."""
    match = _UPSTREAM_ACCOUNT_ID.fullmatch(raw.strip())
    if match is None:
        raise ValueError("not an account ID")
    return f"ACC-{int(match.group(1)):03d}"


def normalise_status(raw: str) -> str:
    status = re.sub(r"[\s-]+", "_", raw.strip().lower())
    if status not in CASE_STATUSES:
        raise ValueError("unknown case status")
    return status


def normalise_priority(raw: str) -> str:
    priority = raw.strip().upper()
    if priority not in PRIORITIES:
        raise ValueError("unknown priority")
    return priority


def normalise_tier(raw: str) -> str:
    tier = raw.strip().lower()
    if tier not in SUPPORT_TIERS:
        raise ValueError("unknown support tier")
    return tier
