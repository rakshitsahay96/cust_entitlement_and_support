"""Mock entitlement system (stands in for an ERP such as NetSuite).

It offers no per-account lookup, only two bulk documents:

    GET /export/accounts.csv   the full nightly export: name, tier, contract end, ARR
    GET /feed/accounts.xml     an intraday change feed: tier and renewal date only

The two disagree in places (account ID padding, tier spelling, and accounts that
changed since the export), as bulk feeds from the same system often do.
"""

from fastapi import APIRouter, Depends, Response

from mocks.state import MockState, get_state

router = APIRouter(tags=["entitlement system"])


@router.get("/export/accounts.csv")
def export_accounts(state: MockState = Depends(get_state)) -> Response:
    return Response(content=state.fixtures.entitlements_csv, media_type="text/csv")


@router.get("/feed/accounts.xml")
def account_feed(state: MockState = Depends(get_state)) -> Response:
    return Response(content=state.fixtures.entitlement_feed_xml, media_type="application/xml")
