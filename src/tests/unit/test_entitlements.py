"""Parsing and merging the entitlement CSV export and XML feed, and the snapshot cache."""

import asyncio
from datetime import date, timedelta

import httpx
import pytest

from platform_api.clock import FixedClock
from platform_api.resilience import CircuitBreaker, UpstreamClient, UpstreamError
from platform_api.upstreams.entitlements import (
    EntitlementClient,
    merge,
    parse_export_csv,
    parse_feed_xml,
)
from tests.harness import ANCHOR, no_sleep

CSV = """account_id,name,support_tier,contract_end,arr_usd
ACC-7,Globex Corporation,Gold,2026-12-01,330000
ACC-77,Acme Corp,Platinum,2027-01-15,480000
ACC-010,"Wayne, Stark & Co",silver,2027-06-30,90000
ACC-015,Broken Row Ltd,Silver,not-a-date,1000
ACC-016,No Tier Ltd,Diamond,2027-01-01,1000
"""

XML = """<?xml version="1.0"?>
<accounts>
  <account id="ACC-007"><tier>Platinum</tier><renewal>2027-01-15</renewal></account>
  <account id="ACC-099"><tier>Gold</tier><renewal>2027-03-01</renewal></account>
</accounts>
"""


def test_csv_rows_are_normalised() -> None:
    accounts = parse_export_csv(CSV)

    assert accounts["ACC-007"].support_tier == "gold"
    assert accounts["ACC-077"].name == "Acme Corp"
    assert accounts["ACC-077"].arr_usd == 480000
    assert accounts["ACC-010"].name == "Wayne, Stark & Co"   # quoted comma survives
    assert accounts["ACC-010"].support_tier == "silver"


def test_unusable_csv_rows_are_skipped_without_losing_the_rest() -> None:
    accounts = parse_export_csv(CSV)

    assert "ACC-015" not in accounts   # bad date
    assert "ACC-016" not in accounts   # unknown tier
    assert len(accounts) == 3


def test_the_xml_feed_overrides_tier_and_renewal_but_not_name_or_arr() -> None:
    merged = merge(parse_export_csv(CSV), parse_feed_xml(XML))

    globex = merged["ACC-007"]
    assert globex.support_tier == "platinum"            # CSV said Gold
    assert globex.renewal_date == date(2027, 1, 15)     # CSV said 2026-12-01
    assert globex.name == "Globex Corporation"
    assert globex.arr_usd == 330000


def test_a_feed_entry_for_an_unknown_account_does_not_create_a_customer() -> None:
    merged = merge(parse_export_csv(CSV), parse_feed_xml(XML))

    assert "ACC-099" not in merged


def test_xml_with_a_dtd_is_refused() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xxxx">]><accounts>&x;</accounts>'

    with pytest.raises(ValueError, match="DTD"):
        parse_feed_xml(bomb)


def test_malformed_xml_is_refused() -> None:
    with pytest.raises(ValueError):
        parse_feed_xml("<accounts><account>")


# ----- Snapshot cache ------------------------------------------------------------


class FakeEntitlementSystem:
    """Serves the two documents and counts requests; can be switched to failing."""

    def __init__(self) -> None:
        self.requests = 0
        self.failing = False
        self.csv = CSV

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.failing:
            return httpx.Response(503)
        if request.url.path.endswith(".csv"):
            return httpx.Response(200, text=self.csv)
        return httpx.Response(200, text=XML)


def make_client(system: FakeEntitlementSystem, clock: FixedClock) -> EntitlementClient:
    upstream = UpstreamClient(
        "entitlement_system",
        httpx.AsyncClient(transport=httpx.MockTransport(system)),
        CircuitBreaker(failure_threshold=100, reset_seconds=1),
        timeout_seconds=1, max_attempts=2, backoff_base_seconds=0, backoff_max_seconds=0,
        sleep=no_sleep,
    )
    return EntitlementClient(upstream, "http://entitlements.test", clock, cache_ttl_seconds=60, max_stale_seconds=3600)


def test_the_snapshot_is_cached_until_the_ttl_expires() -> None:
    system, clock = FakeEntitlementSystem(), FixedClock(ANCHOR)
    client = make_client(system, clock)

    async def scenario() -> None:
        await client.snapshot()
        await client.snapshot()
        assert system.requests == 2          # one CSV + one XML, then served from memory

        clock.advance(timedelta(seconds=61))
        await client.snapshot()
        assert system.requests == 4          # refreshed

    asyncio.run(scenario())


def test_concurrent_requests_share_one_refresh() -> None:
    system = FakeEntitlementSystem()
    client = make_client(system, FixedClock(ANCHOR))

    async def scenario() -> None:
        await asyncio.gather(*(client.snapshot() for _ in range(10)))

    asyncio.run(scenario())
    assert system.requests == 2


def test_a_failed_refresh_serves_the_previous_snapshot_marked_stale() -> None:
    system, clock = FakeEntitlementSystem(), FixedClock(ANCHOR)
    client = make_client(system, clock)

    async def scenario() -> None:
        fresh = await client.snapshot()
        assert fresh.stale is False

        system.failing = True
        clock.advance(timedelta(minutes=5))
        stale = await client.snapshot()
        assert stale.stale is True
        assert stale.accounts == fresh.accounts
        assert stale.fetched_at == fresh.fetched_at     # callers can see how old it is

        system.failing = False
        assert (await client.snapshot()).stale is False

    asyncio.run(scenario())


def test_a_snapshot_older_than_the_maximum_age_is_not_served() -> None:
    system, clock = FakeEntitlementSystem(), FixedClock(ANCHOR)
    client = make_client(system, clock)

    async def scenario() -> None:
        await client.snapshot()
        system.failing = True
        clock.advance(timedelta(hours=2))
        with pytest.raises(UpstreamError):
            await client.snapshot()

    asyncio.run(scenario())


def test_with_no_snapshot_at_all_a_failure_is_raised() -> None:
    system = FakeEntitlementSystem()
    system.failing = True
    client = make_client(system, FixedClock(ANCHOR))

    with pytest.raises(UpstreamError) as raised:
        asyncio.run(client.snapshot())
    assert raised.value.system == "entitlement_system"


def test_an_export_with_no_usable_rows_is_a_bad_response_not_an_empty_customer_list() -> None:
    system = FakeEntitlementSystem()
    system.csv = "account_id,name,support_tier,contract_end,arr_usd\n"
    client = make_client(system, FixedClock(ANCHOR))

    with pytest.raises(UpstreamError) as raised:
        asyncio.run(client.snapshot())
    assert raised.value.kind == "bad_response"
