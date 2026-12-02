"""Adapter for the case system (REST, JSON)."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from platform_api.clock import parse_utc
from platform_api.logging_config import log_event
from platform_api.normalise import (
    ESCALATION_REASONS,
    normalise_account_id,
    normalise_priority,
    normalise_status,
)
from platform_api.resilience import UpstreamClient, UpstreamError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommentRecord:
    id: str
    author: str
    body: str
    created_at: datetime


@dataclass(frozen=True)
class EscalationRecord:
    escalated_at: datetime
    escalated_by: str
    reason_code: str
    justification: str


@dataclass(frozen=True)
class CaseRecord:
    id: str
    account_id: str
    subject: str
    priority: str
    status: str
    opened_at: datetime
    comments: tuple[CommentRecord, ...]
    escalation: EscalationRecord | None
    # Incremented by the case system on every change. The basis of the ETag.
    version: int


class VersionConflict(Exception):
    """The case changed between being read and being written."""


def normalise_case(raw: dict[str, Any]) -> CaseRecord:
    """Map an upstream case record to a CaseRecord. Raises ValueError if it is unusable."""
    try:
        # The upstream mixes key casing ("Status", "Comments", "openedAt").
        fields = {key.lower(): value for key, value in raw.items()}
        escalation = fields.get("escalation")
        return CaseRecord(
            id=str(fields["id"]),
            account_id=normalise_account_id(fields["accountid"]),
            subject=str(fields["subject"]),
            priority=normalise_priority(fields["priority"]),
            status=normalise_status(fields["status"]),
            opened_at=parse_utc(fields["openedat"]),
            comments=tuple(
                _normalise_comment(comment, fallback_id=f"{fields['id']}-{index + 1}")
                for index, comment in enumerate(fields.get("comments") or [])
            ),
            escalation=(
                EscalationRecord(
                    escalated_at=parse_utc(escalation["at"]),
                    escalated_by=str(escalation["by"]),
                    reason_code=_known_reason(escalation["reasonCode"]),
                    justification=str(escalation.get("justification", "")),
                )
                if escalation
                else None
            ),
            version=int(fields.get("version", 1)),
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"malformed case record: {type(error).__name__}") from error


def _known_reason(raw: Any) -> str:
    if raw not in ESCALATION_REASONS:
        raise ValueError("unknown escalation reason")
    return raw


def _normalise_comment(raw: dict[str, Any], fallback_id: str) -> CommentRecord:
    return CommentRecord(
        id=str(raw.get("id") or fallback_id),
        author=str(raw["author"]),
        body=str(raw["body"]),
        created_at=parse_utc(raw["at"]),
    )


class CaseSystemClient:
    def __init__(self, upstream: UpstreamClient, base_url: str) -> None:
        self._upstream = upstream
        self._base_url = base_url.rstrip("/")

    async def list_cases(self) -> list[CaseRecord]:
        response = await self._upstream.request("GET", f"{self._base_url}/cases", retryable=True)
        records = self._json(response).get("records")
        if response.status_code != 200 or not isinstance(records, list):
            raise self._bad_response(f"unexpected list response (HTTP {response.status_code})")

        cases = []
        for raw in records:
            try:
                cases.append(normalise_case(raw))
            except ValueError as error:
                # One bad record must not hide the rest. The ID is logged, not the content.
                log_event(
                    logger, "case_record_skipped", level=logging.WARNING,
                    case_id=raw.get("id") if isinstance(raw, dict) else None, reason=str(error),
                )
        return cases

    async def get_case(self, case_id: str) -> CaseRecord | None:
        response = await self._upstream.request(
            "GET", f"{self._base_url}/cases/{case_id}", retryable=True
        )
        if response.status_code == 404:
            return None
        return self._case(response)

    async def add_comment(
        self, case_id: str, author: str, body: str, idempotency_key: str
    ) -> CommentRecord | None:
        """Returns None when the case does not exist."""
        response = await self._upstream.request(
            "POST",
            f"{self._base_url}/cases/{case_id}/comments",
            # Safe to retry: the case system deduplicates on the idempotency key.
            retryable=True,
            headers={"Idempotency-Key": idempotency_key},
            json={"author": author, "body": body},
        )
        if response.status_code == 404:
            return None
        if response.status_code != 201:
            raise self._bad_response(f"unexpected comment response (HTTP {response.status_code})")
        try:
            return _normalise_comment(self._json(response), fallback_id="")
        except (KeyError, ValueError) as error:
            raise self._bad_response("malformed comment in response") from error

    async def escalate(
        self,
        case: CaseRecord,
        escalated_by: str,
        reason_code: str,
        justification: str,
        idempotency_key: str,
    ) -> CaseRecord:
        """Mark the case escalated, only if it is still at the version that was read."""
        response = await self._upstream.request(
            "PATCH",
            f"{self._base_url}/cases/{case.id}",
            retryable=True,
            headers={"Idempotency-Key": idempotency_key},
            json={
                "Status": "escalated",
                "escalation": {
                    "by": escalated_by,
                    "reasonCode": reason_code,
                    "justification": justification,
                },
                "expectedVersion": case.version,
            },
        )
        if response.status_code == 409:
            raise VersionConflict()
        return self._case(response)

    def _case(self, response: Any) -> CaseRecord:
        if response.status_code != 200:
            raise self._bad_response(f"unexpected case response (HTTP {response.status_code})")
        try:
            return normalise_case(self._json(response))
        except ValueError as error:
            raise self._bad_response(str(error)) from error

    def _json(self, response: Any) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as error:
            raise self._bad_response("response is not JSON") from error
        if not isinstance(payload, dict):
            raise self._bad_response("response is not a JSON object")
        return payload

    def _bad_response(self, reason: str) -> UpstreamError:
        return UpstreamError(self._upstream.system, "bad_response", reason)
