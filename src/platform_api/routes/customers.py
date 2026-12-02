"""GET /v1/customers/{customer_id}: the aggregated customer view."""

import asyncio
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request

from platform_api.auth import SCOPE_CUSTOMERS_READ, SCOPE_FINANCE_READ, Principal
from platform_api.dependencies import caller
from platform_api.errors import ProblemError
from platform_api.logging_config import log_event
from platform_api.normalise import ACCOUNT_ID_PATTERN
from platform_api.resilience import UpstreamError
from platform_api.serialisers import customer_view
from platform_api.services import get_services
from platform_api.upstreams.usage import UsageSummary

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1")


@router.get("/customers/{customer_id}", name="get_customer")
async def get_customer(
    request: Request,
    customer_id: Annotated[str, Path(pattern=ACCOUNT_ID_PATTERN)],
    principal: Annotated[Principal, Depends(caller(SCOPE_CUSTOMERS_READ))],
) -> dict[str, Any]:
    services = get_services(request)
    budget = services.settings.enrichment_budget_seconds

    async def usage_within_budget() -> UsageSummary | None:
        # Usage is optional, so it gets a deadline covering all its retries:
        # the caller should not wait long for data the response can do without.
        try:
            return await asyncio.wait_for(services.usage.latest_usage(customer_id), timeout=budget)
        except TimeoutError as error:
            raise UpstreamError("usage_warehouse", "timeout", f"no answer within {budget}s budget") from error

    # The two upstreams are independent, so they are called at the same time.
    # return_exceptions keeps a usage failure from cancelling the entitlement call.
    snapshot, usage = await asyncio.gather(
        services.entitlements.snapshot(),
        usage_within_budget(),
        return_exceptions=True,
    )

    # Entitlement is the core of the resource: without it there is nothing to return.
    if isinstance(snapshot, BaseException):
        raise snapshot
    record = snapshot.accounts.get(customer_id)
    if record is None:
        raise ProblemError("not-found", f"Customer {customer_id} does not exist.")

    # Usage is an enrichment: if the warehouse is down, say so and return the rest.
    usage_unavailable = False
    if isinstance(usage, UpstreamError):
        log_event(
            logger, "customer_view_degraded", level=logging.WARNING,
            customer_id=customer_id, upstream=usage.system, reason=usage.reason,
        )
        usage, usage_unavailable = None, True
    elif isinstance(usage, BaseException):
        raise usage

    include_arr = principal.has_scope(SCOPE_FINANCE_READ)
    request.state.audit_detail = {"arr_disclosed": include_arr, "degraded": usage_unavailable or snapshot.stale}
    return customer_view(
        record, snapshot, usage, usage_unavailable, include_arr, today=services.clock.now().date()
    )
