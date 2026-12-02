"""Builds the response bodies defined in openapi.yaml from internal records.

This is the only place that decides what leaves the API, including which fields
are withheld from which callers.
"""

import hashlib
from datetime import date
from typing import Any

from platform_api.clock import utc_iso
from platform_api.upstreams.cases import CaseRecord, CommentRecord
from platform_api.upstreams.entitlements import EntitlementRecord, EntitlementSnapshot
from platform_api.upstreams.usage import UsageSummary

ARR_FIELD = "entitlement.arr_usd"


def customer_view(
    record: EntitlementRecord,
    snapshot: EntitlementSnapshot,
    usage: UsageSummary | None,
    usage_unavailable: bool,
    include_arr: bool,
    today: date,
) -> dict[str, Any]:
    entitlement: dict[str, Any] = {
        "support_tier": record.support_tier,
        "renewal_date": record.renewal_date.isoformat(),
        "days_to_renewal": (record.renewal_date - today).days,
        "as_of": utc_iso(snapshot.fetched_at),
    }
    # Field-level authorisation: ARR is added only for callers allowed to see it.
    if include_arr:
        entitlement["arr_usd"] = record.arr_usd

    degraded_reasons = []
    if usage_unavailable:
        degraded_reasons.append("usage_unavailable")
    if snapshot.stale:
        degraded_reasons.append("entitlement_stale")

    return {
        "id": record.account_id,
        "name": record.name,
        "entitlement": entitlement,
        "usage": _usage_view(usage) if usage else None,
        "degraded": bool(degraded_reasons),
        "degraded_reasons": degraded_reasons,
        "redacted_fields": [] if include_arr else [ARR_FIELD],
    }


def _usage_view(usage: UsageSummary) -> dict[str, Any]:
    return {
        "month": usage.month,
        "protected_tb": usage.protected_tb,
        "api_calls": usage.api_calls,
        "active_users": usage.active_users,
        "api_calls_change_pct": usage.api_calls_change_pct,
        "active_users_change_pct": usage.active_users_change_pct,
    }


def case_summary(case: CaseRecord, entitlement: EntitlementRecord | None) -> dict[str, Any]:
    return {
        "id": case.id,
        "account_id": case.account_id,
        "subject": case.subject,
        "priority": case.priority,
        "status": case.status,
        "opened_at": utc_iso(case.opened_at),
        "comment_count": len(case.comments),
        "customer": (
            {
                "name": entitlement.name,
                "support_tier": entitlement.support_tier,
                "renewal_date": entitlement.renewal_date.isoformat(),
            }
            if entitlement
            else None
        ),
    }


def case_detail(case: CaseRecord, entitlement: EntitlementRecord | None) -> dict[str, Any]:
    escalation = case.escalation
    return {
        **case_summary(case, entitlement),
        "comments": [comment_view(comment) for comment in case.comments],
        "escalation": (
            {
                "escalated_at": utc_iso(escalation.escalated_at),
                "escalated_by": escalation.escalated_by,
                "reason_code": escalation.reason_code,
                "justification": escalation.justification,
            }
            if escalation
            else None
        ),
    }


def comment_view(comment: CommentRecord) -> dict[str, Any]:
    return {
        "id": comment.id,
        "author": comment.author,
        "body": comment.body,
        "created_at": utc_iso(comment.created_at),
    }


def case_etag(case: CaseRecord) -> str:
    """A strong ETag derived from the case system's version counter.

    Hashed so clients treat it as opaque and cannot guess the next value.
    """
    digest = hashlib.sha256(f"{case.id}:{case.version}".encode()).hexdigest()[:16]
    return f'"{digest}"'


def etag_matches(header_value: str, etag: str) -> bool:
    """True if `etag` is one of the entity tags in an If-Match / If-None-Match header.

    The wildcard `*` is not honoured: it would let a client skip the check the
    header exists to enforce.
    """
    candidates = [candidate.strip().removeprefix("W/") for candidate in header_value.split(",")]
    return etag in candidates
