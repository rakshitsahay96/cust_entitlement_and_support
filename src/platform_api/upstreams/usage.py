"""Adapter for the usage warehouse (SQL over HTTP)."""

from dataclasses import dataclass

from platform_api.resilience import UpstreamClient, UpstreamError

# Bind parameters only: no value is ever formatted into the statement.
LATEST_TWO_MONTHS_SQL = (
    "SELECT month, protected_tb, api_calls, active_users"
    " FROM usage_monthly WHERE account_id = ? ORDER BY month DESC LIMIT 2"
)


@dataclass(frozen=True)
class UsageSummary:
    month: str
    protected_tb: float
    api_calls: int
    active_users: int
    # Change against the previous month, in percent. None when there is no previous month.
    api_calls_change_pct: float | None
    active_users_change_pct: float | None


def _change_pct(current: float, previous: float | None) -> float | None:
    if previous is None or previous == 0:
        return None
    return round((current - previous) / previous * 100, 1)


class UsageWarehouseClient:
    def __init__(self, upstream: UpstreamClient, base_url: str) -> None:
        self._upstream = upstream
        self._base_url = base_url.rstrip("/")

    async def latest_usage(self, account_id: str) -> UsageSummary | None:
        """The latest month of usage for an account, or None if it has none."""
        response = await self._upstream.request(
            "POST",
            f"{self._base_url}/queries",
            # A read expressed as POST: repeating it changes nothing.
            retryable=True,
            json={"sql": LATEST_TWO_MONTHS_SQL, "params": [account_id]},
        )
        if response.status_code != 200:
            raise self._bad_response(f"query failed (HTTP {response.status_code})")
        try:
            rows = response.json()["rows"]
            if not rows:
                return None
            month, protected_tb, api_calls, active_users = rows[0]
            previous = rows[1] if len(rows) > 1 else None
            return UsageSummary(
                month=str(month),
                protected_tb=float(protected_tb),
                api_calls=int(api_calls),
                active_users=int(active_users),
                api_calls_change_pct=_change_pct(api_calls, previous[2] if previous else None),
                active_users_change_pct=_change_pct(active_users, previous[3] if previous else None),
            )
        except (ValueError, KeyError, TypeError, IndexError) as error:
            raise self._bad_response("unexpected result shape") from error

    def _bad_response(self, reason: str) -> UpstreamError:
        return UpstreamError(self._upstream.system, "bad_response", reason)
