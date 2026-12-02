"""HTTP client for the platform API. Forwards the delegated user token and a correlation ID."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, body: Any, correlation_id: str) -> None:
        self.status = status
        self.body = body
        self.correlation_id = correlation_id
        detail = body.get("detail") if isinstance(body, dict) else body
        super().__init__(f"API {status}: {detail}")


class PlatformClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        http: httpx.Client | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def search_cases(self, **params: Any) -> tuple[dict[str, Any], str]:
        return self._request("GET", "/v1/cases", params=self._clean(params))

    def get_customer(self, customer_id: str) -> tuple[dict[str, Any], str]:
        return self._request("GET", f"/v1/customers/{customer_id}")

    def get_case(self, case_id: str) -> tuple[dict[str, Any], str]:
        return self._request("GET", f"/v1/cases/{case_id}")

    def get_case_with_etag(self, case_id: str) -> tuple[dict[str, Any], str, str]:
        """Return (body, etag, correlation_id)."""
        correlation_id = uuid.uuid4().hex
        response = self._http.get(
            f"{self._base}/v1/cases/{case_id}",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json, application/problem+json",
                "X-Correlation-Id": correlation_id,
            },
        )
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {"raw": response.text[:200]}
        if response.status_code >= 400:
            raise ApiError(response.status_code, body, correlation_id)
        etag = response.headers.get("etag")
        if not etag:
            raise ApiError(502, {"detail": "case response had no ETag"}, correlation_id)
        return body, etag, correlation_id

    def add_comment(self, case_id: str, body: str, idempotency_key: str) -> tuple[dict[str, Any], str]:
        return self._request(
            "POST",
            f"/v1/cases/{case_id}/comments",
            json={"body": body},
            headers={"Idempotency-Key": idempotency_key},
        )

    def escalate(
        self, case_id: str, reason_code: str, justification: str, etag: str, idempotency_key: str
    ) -> tuple[dict[str, Any], str]:
        return self._request(
            "POST",
            f"/v1/cases/{case_id}/escalate",
            json={"reason_code": reason_code, "justification": justification},
            headers={"Idempotency-Key": idempotency_key, "If-Match": etag},
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], str]:
        correlation_id = uuid.uuid4().hex
        response = self._http.request(
            method,
            self._base + path,
            params=params,
            json=json,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json, application/problem+json",
                "X-Correlation-Id": correlation_id,
                **(headers or {}),
            },
        )
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {"raw": response.text[:200]}
        if response.status_code >= 400:
            raise ApiError(response.status_code, body, correlation_id)
        if response.status_code == 304:
            return {}, correlation_id
        return body, correlation_id

    @staticmethod
    def _clean(params: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in params.items() if value is not None}


def relative_to_absolute(
    *,
    open_longer_than_hours: int | None,
    renewal_within_days: int | None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Convert relative MCP filters into the API's absolute date/datetime filters."""
    now = now or datetime.now(timezone.utc)
    out: dict[str, str] = {}
    if open_longer_than_hours is not None:
        before = now - timedelta(hours=open_longer_than_hours)
        out["opened_before"] = before.strftime("%Y-%m-%dT%H:%M:%SZ")
    if renewal_within_days is not None:
        out["renewal_from"] = now.date().isoformat()
        out["renewal_to"] = (now.date() + timedelta(days=renewal_within_days)).isoformat()
    return out
