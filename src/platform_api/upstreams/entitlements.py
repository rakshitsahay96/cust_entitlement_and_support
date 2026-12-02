"""Adapter for the entitlement system (CSV export + XML change feed).

The entitlement system has no per-account lookup, only two bulk documents, so
this adapter builds an in-memory snapshot of all accounts and refreshes it when
it is older than the cache TTL.

Merge rule: the CSV export is the base (it alone has the name and ARR). The XML
feed is newer, so where it lists an account its tier and renewal date win.

Failure rule: a refresh needs both documents. Using the CSV alone when the feed
is down would silently serve tiers and renewal dates that the feed has since
corrected. If a refresh fails, the previous snapshot is served and marked stale
(up to a maximum age); with no snapshot at all, the error is raised.
"""

import asyncio
import csv
import io
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from platform_api.clock import Clock
from platform_api.logging_config import log_event
from platform_api.normalise import normalise_account_id, normalise_tier
from platform_api.resilience import UpstreamClient, UpstreamError

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class EntitlementRecord:
    account_id: str
    name: str
    support_tier: str
    renewal_date: date
    arr_usd: int


@dataclass(frozen=True)
class EntitlementSnapshot:
    accounts: dict[str, EntitlementRecord]
    fetched_at: datetime
    # True when the entitlement system could not be reached and this is an older copy.
    stale: bool = False


def parse_export_csv(text: str) -> dict[str, EntitlementRecord]:
    """Parse the CSV export. Rows that cannot be used are skipped and logged, not guessed at."""
    accounts: dict[str, EntitlementRecord] = {}
    for line_number, row in enumerate(csv.DictReader(io.StringIO(text)), start=2):
        try:
            record = EntitlementRecord(
                account_id=normalise_account_id(row["account_id"]),
                name=row["name"].strip(),
                support_tier=normalise_tier(row["support_tier"]),
                renewal_date=date.fromisoformat(row["contract_end"].strip()),
                arr_usd=int(row["arr_usd"]),
            )
            if not record.name or record.arr_usd < 0:
                raise ValueError("empty name or negative ARR")
        except (KeyError, ValueError, AttributeError, TypeError) as error:
            # The line number identifies the row; its content (which includes ARR) is not logged.
            log_event(
                logger, "entitlement_row_skipped", level=logging.WARNING,
                source="csv_export", line=line_number, reason=str(error) or type(error).__name__,
            )
            continue
        accounts[record.account_id] = record
    return accounts


def parse_feed_xml(text: str) -> dict[str, tuple[str, date]]:
    """Parse the XML change feed into {account_id: (support_tier, renewal_date)}."""
    # The standard library parser does not fetch external entities, but it does expand
    # internal ones. The feed has no reason to declare any, so a DTD is refused outright.
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("XML feed must not contain a DTD")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise ValueError("XML feed is not well-formed") from error

    changes: dict[str, tuple[str, date]] = {}
    for element in root.iter("account"):
        try:
            account_id = normalise_account_id(element.get("id", ""))
            tier = normalise_tier(element.findtext("tier", ""))
            renewal = date.fromisoformat(element.findtext("renewal", "").strip())
        except ValueError as error:
            log_event(
                logger, "entitlement_row_skipped", level=logging.WARNING,
                source="xml_feed", account_id=element.get("id"), reason=str(error),
            )
            continue
        changes[account_id] = (tier, renewal)
    return changes


def merge(
    export: dict[str, EntitlementRecord], feed: dict[str, tuple[str, date]]
) -> dict[str, EntitlementRecord]:
    merged = dict(export)
    for account_id, (tier, renewal) in feed.items():
        base = merged.get(account_id)
        if base is None:
            # The feed alone has no name or ARR, so it cannot create a customer.
            log_event(
                logger, "entitlement_feed_account_unknown", level=logging.WARNING,
                account_id=account_id,
            )
            continue
        merged[account_id] = replace(base, support_tier=tier, renewal_date=renewal)
    return merged


class EntitlementClient:
    def __init__(
        self,
        upstream: UpstreamClient,
        base_url: str,
        clock: Clock,
        cache_ttl_seconds: float,
        max_stale_seconds: float,
    ) -> None:
        self._upstream = upstream
        self._base_url = base_url.rstrip("/")
        self._clock = clock
        self._cache_ttl = timedelta(seconds=cache_ttl_seconds)
        self._max_stale = timedelta(seconds=max_stale_seconds)
        self._snapshot: EntitlementSnapshot | None = None
        self._refresh_lock = asyncio.Lock()

    async def snapshot(self) -> EntitlementSnapshot:
        """Return current entitlement data, refreshing it if the cached copy has expired."""
        cached = self._snapshot
        if cached is not None and self._clock.now() - cached.fetched_at < self._cache_ttl:
            return cached

        # One refresh at a time: concurrent requests wait for it instead of each
        # downloading the export.
        async with self._refresh_lock:
            cached = self._snapshot
            if cached is not None and self._clock.now() - cached.fetched_at < self._cache_ttl:
                return cached
            try:
                self._snapshot = await self._fetch()
                return self._snapshot
            except UpstreamError as error:
                if cached is None or self._clock.now() - cached.fetched_at > self._max_stale:
                    raise
                log_event(
                    logger, "entitlement_snapshot_stale", level=logging.WARNING,
                    reason=error.reason, fetched_at=cached.fetched_at.isoformat(),
                )
                return replace(cached, stale=True)

    async def _fetch(self) -> EntitlementSnapshot:
        export_text, feed_text = await asyncio.gather(
            self._document("/export/accounts.csv"),
            self._document("/feed/accounts.xml"),
        )
        try:
            feed = parse_feed_xml(feed_text)
        except ValueError as error:
            raise UpstreamError(self._upstream.system, "bad_response", str(error)) from error
        export = parse_export_csv(export_text)
        if not export:
            raise UpstreamError(self._upstream.system, "bad_response", "export has no usable rows")
        return EntitlementSnapshot(accounts=merge(export, feed), fetched_at=self._clock.now())

    async def _document(self, path: str) -> str:
        response = await self._upstream.request("GET", self._base_url + path, retryable=True)
        if response.status_code != 200:
            raise UpstreamError(
                self._upstream.system, "bad_response", f"{path}: HTTP {response.status_code}"
            )
        if len(response.content) > MAX_DOCUMENT_BYTES:
            raise UpstreamError(self._upstream.system, "bad_response", f"{path}: document too large")
        return response.text
