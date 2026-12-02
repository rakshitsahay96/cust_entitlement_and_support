"""A sample consumer of the case.escalated webhook.

It shows what a receiver has to do: verify the signature over the raw body,
reject stale timestamps, and deduplicate on the message ID because deliveries
are at-least-once.
"""

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from mocks.state import MockState, get_state
from platform_api.webhook_signing import WebhookVerificationError, verify

router = APIRouter(tags=["webhook receiver"])


@router.post("/case-escalated", status_code=204)
async def receive(request: Request, state: MockState = Depends(get_state)) -> Response:
    raw_body = await request.body()
    try:
        verify(state.webhook_secret, request.headers, raw_body, now=state.clock.now())
    except WebhookVerificationError as error:
        raise HTTPException(status_code=401, detail=str(error)) from error

    message_id = request.headers["webhook-id"]
    with state.lock:
        already_received = any(item["webhook_id"] == message_id for item in state.received_webhooks)
        if not already_received:
            state.received_webhooks.append({"webhook_id": message_id, "event": json.loads(raw_body)})
    # A duplicate is acknowledged the same way, so the sender stops retrying.
    return Response(status_code=204)


@router.get("/events")
def list_events(state: MockState = Depends(get_state)) -> dict:
    return {"count": len(state.received_webhooks), "events": state.received_webhooks}


@router.delete("/events", status_code=204)
def clear_events(state: MockState = Depends(get_state)) -> None:
    state.received_webhooks.clear()
