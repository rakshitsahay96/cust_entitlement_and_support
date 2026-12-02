"""Fault injection for the mocks, so the API's resilience can be exercised on demand.

    curl -X PUT 127.0.0.1:8001/_faults/usage-warehouse -H 'content-type: application/json' -d '{"mode":"error"}'
    curl -X DELETE 127.0.0.1:8001/_faults
"""

import asyncio
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from mocks.state import SYSTEMS, Fault, FaultMode, MockState, get_state

router = APIRouter(prefix="/_faults", tags=["fault injection"])


class FaultRequest(BaseModel):
    mode: FaultMode
    latency_ms: int = Field(default=0, ge=0, le=60_000)
    fail_count: int = Field(default=0, ge=0, le=100)


@router.get("")
def list_faults(state: MockState = Depends(get_state)) -> dict:
    return {
        "faults": {system: asdict(fault) for system, fault in state.faults.items()},
        "request_counts": state.request_counts,
    }


@router.put("/{system}")
def set_fault(system: str, body: FaultRequest, state: MockState = Depends(get_state)) -> dict:
    if system not in SYSTEMS:
        raise HTTPException(status_code=404, detail=f"unknown system; expected one of {list(SYSTEMS)}")
    state.faults[system] = Fault(**body.model_dump())
    return asdict(state.faults[system])


@router.delete("", status_code=204)
def reset_faults(state: MockState = Depends(get_state)) -> None:
    state.reset_faults()


def fault_gate(system: str):
    """A dependency that applies the configured fault before the mock handles a request."""

    async def gate(request: Request) -> None:
        state: MockState = request.app.state.mock
        state.request_counts[system] += 1
        fault = state.faults[system]

        if fault.mode == "slow":
            await asyncio.sleep(fault.latency_ms / 1000)
        elif fault.mode == "error":
            raise HTTPException(status_code=503, detail="injected fault: error")
        elif fault.mode == "flaky" and fault.fail_count > 0:
            fault.fail_count -= 1
            raise HTTPException(status_code=503, detail="injected fault: flaky")

    return gate
