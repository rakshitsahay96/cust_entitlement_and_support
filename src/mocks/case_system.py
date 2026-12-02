"""Mock case system (stands in for a SaaS such as Salesforce).

Records keep the upstream shape from the assignment appendix, including its mixed
field casing (`Status`, `Comments`) and inconsistent status spellings. Cleaning
that up is the platform API's job, not the mock's.

Writes accept an Idempotency-Key header and return the first result again when a
key is reused, which is what lets the platform API retry them safely.
"""

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from mocks.state import MockState, get_state
from platform_api.clock import utc_iso

router = APIRouter(tags=["case system"])


class NewComment(BaseModel):
    author: str = Field(min_length=1)
    body: str = Field(min_length=1)


class Escalation(BaseModel):
    by: str
    reasonCode: str
    justification: str


class CaseUpdate(BaseModel):
    Status: str
    escalation: Escalation | None = None
    # When set, the update is applied only if the record is still at this version.
    expectedVersion: int | None = None


@router.get("/cases")
def list_cases(state: MockState = Depends(get_state)) -> dict:
    records = list(state.cases.values())
    return {"totalSize": len(records), "records": records}


@router.get("/cases/{case_id}")
def get_case(case_id: str, state: MockState = Depends(get_state)) -> dict:
    return _find(state, case_id)


@router.post("/cases/{case_id}/comments", status_code=201)
def add_comment(
    case_id: str,
    body: NewComment,
    idempotency_key: str | None = Header(default=None),
    state: MockState = Depends(get_state),
) -> dict:
    with state.lock:
        if idempotency_key and idempotency_key in state.handled_writes:
            return state.handled_writes[idempotency_key][1]

        case = _find(state, case_id)
        comment = {
            "id": state.new_comment_id(),
            "author": body.author,
            "body": body.body,
            "at": utc_iso(state.clock.now()),
        }
        case["Comments"].append(comment)
        case["version"] += 1

        if idempotency_key:
            state.handled_writes[idempotency_key] = (201, comment)
        return comment


@router.patch("/cases/{case_id}")
def update_case(
    case_id: str,
    body: CaseUpdate,
    idempotency_key: str | None = Header(default=None),
    state: MockState = Depends(get_state),
) -> dict:
    with state.lock:
        if idempotency_key and idempotency_key in state.handled_writes:
            return state.handled_writes[idempotency_key][1]

        case = _find(state, case_id)
        if body.expectedVersion is not None and body.expectedVersion != case["version"]:
            raise HTTPException(
                status_code=409,
                detail={"error": "version_conflict", "currentVersion": case["version"]},
            )

        case["Status"] = body.Status
        if body.escalation is not None:
            case["escalation"] = {"at": utc_iso(state.clock.now()), **body.escalation.model_dump()}
        case["version"] += 1

        # Store a copy: later changes to the live record must not alter a replayed response.
        snapshot = {**case, "Comments": list(case["Comments"])}
        if idempotency_key:
            state.handled_writes[idempotency_key] = (200, snapshot)
        return snapshot


def _find(state: MockState, case_id: str) -> dict:
    case = state.cases.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="case not found")
    return case
