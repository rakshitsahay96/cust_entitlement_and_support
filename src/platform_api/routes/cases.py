"""Case endpoints: search, read, comment, escalate."""

import logging
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from platform_api.auth import SCOPE_CASES_ESCALATE, SCOPE_CASES_READ, SCOPE_CASES_WRITE, Principal
from platform_api.dependencies import caller, parse_body, require_idempotency_key
from platform_api.errors import ProblemError, validation_problem
from platform_api.escalation import check_entitlement, check_state, needs_entitlement
from platform_api.idempotency import request_fingerprint, run_idempotent
from platform_api.logging_config import log_event
from platform_api.normalise import ACCOUNT_ID_PATTERN, CASE_ID_PATTERN
from platform_api.pagination import decode_cursor, encode_cursor, paginate, search_fingerprint
from platform_api.resilience import UpstreamError
from platform_api.serialisers import case_detail, case_etag, case_summary, comment_view, etag_matches
from platform_api.services import Services, get_services
from platform_api.store import StoredResponse
from platform_api.upstreams.cases import CaseRecord, VersionConflict
from platform_api.upstreams.entitlements import EntitlementRecord
from platform_api.webhooks import EVENT_CASE_ESCALATED, build_case_escalated_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1")

CaseStatus = Literal["open", "in_progress", "escalated", "resolved", "closed"]
Priority = Literal["P1", "P2", "P3", "P4"]
SupportTier = Literal["platinum", "gold", "silver", "bronze"]
SortOrder = Literal["opened_at", "-opened_at", "priority", "-priority"]
EscalationReason = Literal[
    "sla_breach", "business_impact", "customer_request", "executive_request", "security_incident"
]

CaseId = Annotated[str, Path(pattern=CASE_ID_PATTERN)]

LIST_PARAMETERS = frozenset({
    "status", "priority", "account_id", "support_tier", "opened_before", "opened_after",
    "renewal_from", "renewal_to", "sort", "limit", "cursor",
})


class NewComment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    body: str = Field(min_length=1, max_length=4000)


class EscalationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason_code: EscalationReason
    justification: str = Field(min_length=10, max_length=1000)


@router.get("/cases", name="list_cases")
async def list_cases(
    request: Request,
    principal: Annotated[Principal, Depends(caller(SCOPE_CASES_READ))],
    status: Annotated[list[CaseStatus] | None, Query(max_length=5)] = None,
    priority: Annotated[list[Priority] | None, Query(max_length=4)] = None,
    account_id: Annotated[str | None, Query(pattern=ACCOUNT_ID_PATTERN)] = None,
    support_tier: Annotated[list[SupportTier] | None, Query(max_length=4)] = None,
    opened_before: AwareDatetime | None = None,
    opened_after: AwareDatetime | None = None,
    renewal_from: date | None = None,
    renewal_to: date | None = None,
    sort: SortOrder = "-opened_at",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> dict[str, Any]:
    # A misspelt filter that is silently ignored returns a plausible but wrong
    # answer (every case instead of the filtered ones). Refuse it instead.
    unknown = sorted(set(request.query_params.keys()) - LIST_PARAMETERS)
    if unknown:
        raise validation_problem(
            [{"field": f"query.{name}", "message": "Unknown query parameter."} for name in unknown]
        )

    services = get_services(request)
    filters = {
        "status": sorted(set(status or [])),
        "priority": sorted(set(priority or [])),
        "account_id": account_id,
        "support_tier": sorted(set(support_tier or [])),
        "opened_before": opened_before,
        "opened_after": opened_after,
        "renewal_from": renewal_from,
        "renewal_to": renewal_to,
    }
    fingerprint = search_fingerprint(filters, sort)
    after = decode_cursor(cursor, fingerprint, sort) if cursor else None

    cases = await services.cases.list_cases()
    uses_entitlement_filter = bool(support_tier or renewal_from or renewal_to)
    accounts, degraded_reasons = await _entitlements(services, required=uses_entitlement_filter)

    def matches(case: CaseRecord) -> bool:
        if filters["status"] and case.status not in filters["status"]:
            return False
        if filters["priority"] and case.priority not in filters["priority"]:
            return False
        if account_id and case.account_id != account_id:
            return False
        if opened_before and not case.opened_at < opened_before:
            return False
        if opened_after and not case.opened_at > opened_after:
            return False
        if uses_entitlement_filter:
            # A case whose customer is unknown cannot satisfy a filter on the customer.
            customer = accounts.get(case.account_id)
            if customer is None:
                return False
            if filters["support_tier"] and customer.support_tier not in filters["support_tier"]:
                return False
            if renewal_from and customer.renewal_date < renewal_from:
                return False
            if renewal_to and customer.renewal_date > renewal_to:
                return False
        return True

    page, next_key = paginate([case for case in cases if matches(case)], sort, limit, after)
    request.state.audit_detail = {"returned": len(page), "degraded": bool(degraded_reasons)}
    return {
        "data": [case_summary(case, accounts.get(case.account_id)) for case in page],
        "page": {
            "limit": limit,
            "next_cursor": encode_cursor(next_key, fingerprint) if next_key else None,
        },
        "degraded": bool(degraded_reasons),
        "degraded_reasons": degraded_reasons,
    }


@router.get("/cases/{case_id}", name="get_case")
async def get_case(
    request: Request,
    case_id: CaseId,
    principal: Annotated[Principal, Depends(caller(SCOPE_CASES_READ))],
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    services = get_services(request)
    case = await _find_case(services, case_id)
    etag = case_etag(case)
    if if_none_match and etag_matches(if_none_match, etag):
        return Response(status_code=304, headers={"ETag": etag})

    accounts, _ = await _entitlements(services, required=False)
    return JSONResponse(case_detail(case, accounts.get(case.account_id)), headers={"ETag": etag})


@router.post("/cases/{case_id}/comments", name="add_case_comment")
async def add_case_comment(
    request: Request,
    case_id: CaseId,
    principal: Annotated[Principal, Depends(caller(SCOPE_CASES_WRITE, write=True))],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> Response:
    services = get_services(request)
    key = require_idempotency_key(idempotency_key)
    payload = await parse_body(request, NewComment)
    fingerprint = request_fingerprint("POST", request.url.path, payload.model_dump())

    async def operation() -> StoredResponse:
        comment = await services.cases.add_comment(
            case_id,
            # The author is always the authenticated user; a caller cannot post as someone else.
            author=principal.subject,
            body=payload.body,
            idempotency_key=_upstream_key(principal, key),
        )
        if comment is None:
            raise ProblemError("not-found", f"Case {case_id} does not exist.")
        return StoredResponse(201, {"Location": f"/v1/cases/{case_id}"}, comment_view(comment))

    stored, replayed = await run_idempotent(services, principal, key, fingerprint, operation)
    request.state.audit_detail = {"comment_id": stored.body["id"], "replayed": replayed}
    return _stored_response(stored, replayed)


@router.post("/cases/{case_id}/escalate", name="escalate_case")
async def escalate_case(
    request: Request,
    case_id: CaseId,
    principal: Annotated[Principal, Depends(caller(SCOPE_CASES_ESCALATE, write=True))],
    idempotency_key: Annotated[str | None, Header()] = None,
    if_match: Annotated[str | None, Header()] = None,
) -> Response:
    services = get_services(request)
    key = require_idempotency_key(idempotency_key)
    if not if_match:
        raise ProblemError(
            "precondition-required", f"Send If-Match with the ETag from GET /v1/cases/{case_id}."
        )
    payload = await parse_body(request, EscalationRequest)
    fingerprint = request_fingerprint(
        "POST", request.url.path, {**payload.model_dump(), "if_match": if_match}
    )
    # Set before the attempt, so a refused escalation is audited with its reason code too.
    audit_detail: dict[str, Any] = {"reason_code": payload.reason_code}
    request.state.audit_detail = audit_detail

    async def operation() -> StoredResponse:
        case = await _find_case(services, case_id)

        # Optimistic concurrency: the caller must have decided on the current state.
        current_etag = case_etag(case)
        if not etag_matches(if_match, current_etag):
            raise _precondition_failed(case, current_etag)

        check_state(case)
        # Entitlement is fetched only when the rule for this priority depends on it,
        # so a P1 can still be escalated while the entitlement system is down.
        entitlement: EntitlementRecord | None = None
        if needs_entitlement(case):
            snapshot = await services.entitlements.snapshot()
            entitlement = snapshot.accounts.get(case.account_id)
        check_entitlement(case, entitlement)

        try:
            escalated = await services.cases.escalate(
                case,
                escalated_by=principal.subject,
                reason_code=payload.reason_code,
                justification=payload.justification,
                idempotency_key=_upstream_key(principal, key),
            )
        except VersionConflict as error:
            # Someone changed the case between our read and our write.
            raise _precondition_failed(case) from error

        event_id, event_payload = build_case_escalated_event(escalated, services.clock.now())
        queued = services.store.delivery_enqueue(
            event_id, EVENT_CASE_ESCALATED, event_payload, services.clock.now()
        )
        audit_detail.update(event_id=event_id, deliveries_queued=queued)
        log_event(logger, "case_escalated", case_id=case_id, event_id=event_id, deliveries_queued=queued)

        accounts, _ = await _entitlements(services, required=False)
        return StoredResponse(
            200, {"ETag": case_etag(escalated)}, case_detail(escalated, accounts.get(escalated.account_id))
        )

    stored, replayed = await run_idempotent(services, principal, key, fingerprint, operation)
    audit_detail["replayed"] = replayed
    return _stored_response(stored, replayed)


async def _find_case(services: Services, case_id: str) -> CaseRecord:
    case = await services.cases.get_case(case_id)
    if case is None:
        raise ProblemError("not-found", f"Case {case_id} does not exist.")
    return case


async def _entitlements(
    services: Services, *, required: bool
) -> tuple[dict[str, EntitlementRecord], list[str]]:
    """Entitlement records by account, plus the reasons the data is degraded (if it is).

    When entitlement data is only an enrichment (`required=False`) a failure
    degrades the response instead of failing the request.
    """
    try:
        snapshot = await services.entitlements.snapshot()
    except UpstreamError as error:
        if required:
            raise
        log_event(
            logger, "case_enrichment_degraded", level=logging.WARNING,
            upstream=error.system, reason=error.reason,
        )
        return {}, ["entitlement_unavailable"]
    return snapshot.accounts, (["entitlement_stale"] if snapshot.stale else [])


def _upstream_key(principal: Principal, key: str) -> str:
    """The idempotency key sent to the case system, scoped so two callers' keys cannot collide."""
    return f"{principal.subject}:{key}"


def _precondition_failed(case: CaseRecord, current_etag: str | None = None) -> ProblemError:
    return ProblemError(
        "precondition-failed",
        f"Case {case.id} was modified after you read it. Fetch it again and retry.",
        headers={"ETag": current_etag} if current_etag else None,
    )


def _stored_response(stored: StoredResponse, replayed: bool) -> JSONResponse:
    headers = dict(stored.headers)
    if replayed:
        headers["Idempotency-Replayed"] = "true"
    return JSONResponse(stored.body, status_code=stored.status, headers=headers)
