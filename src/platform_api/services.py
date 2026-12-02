"""Builds and holds the objects a request needs: store, upstream adapters, limiter, dispatcher."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from fastapi import Request

from platform_api.clock import Clock
from platform_api.config import Settings
from platform_api.ratelimit import RateLimiter
from platform_api.resilience import CircuitBreaker, UpstreamClient
from platform_api.store import Store
from platform_api.upstreams.cases import CaseSystemClient
from platform_api.upstreams.entitlements import EntitlementClient
from platform_api.upstreams.usage import UsageWarehouseClient
from platform_api.webhooks import EVENT_CASE_ESCALATED, WebhookDispatcher

LOCAL_SUBSCRIPTION_ID = "sub_local_receiver"
WEBHOOK_SECRET_REF = "WEBHOOK_SIGNING_SECRET"


@dataclass
class Services:
    settings: Settings
    clock: Clock
    store: Store
    cases: CaseSystemClient
    entitlements: EntitlementClient
    usage: UsageWarehouseClient
    rate_limiter: RateLimiter
    dispatcher: WebhookDispatcher
    upstream_http: httpx.AsyncClient
    webhook_http: httpx.AsyncClient

    async def aclose(self) -> None:
        await self.upstream_http.aclose()
        await self.webhook_http.aclose()
        self.store.close()


def build_services(
    settings: Settings,
    clock: Clock,
    *,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    webhook_transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Services:
    """Wire everything up. The transports and `sleep` exist so tests can run without sockets or waits."""
    store = Store(settings.database_path)
    upstream_http = httpx.AsyncClient(transport=upstream_transport)
    # Redirects stay off: a receiver must not be able to bounce a signed event elsewhere.
    webhook_http = httpx.AsyncClient(transport=webhook_transport, follow_redirects=False)

    def upstream(system: str) -> UpstreamClient:
        # One breaker per system, so one failing upstream does not block the others.
        return UpstreamClient(
            system,
            upstream_http,
            CircuitBreaker(settings.circuit_failure_threshold, settings.circuit_reset_seconds),
            timeout_seconds=settings.upstream_timeout_seconds,
            max_attempts=settings.upstream_max_attempts,
            backoff_base_seconds=settings.upstream_backoff_base_seconds,
            backoff_max_seconds=settings.upstream_backoff_max_seconds,
            sleep=sleep,
        )

    if settings.webhook_receiver_url:
        store.subscription_upsert(
            LOCAL_SUBSCRIPTION_ID, EVENT_CASE_ESCALATED, settings.webhook_receiver_url,
            WEBHOOK_SECRET_REF, clock.now(),
        )

    return Services(
        settings=settings,
        clock=clock,
        store=store,
        cases=CaseSystemClient(upstream("case_system"), settings.case_system_url),
        entitlements=EntitlementClient(
            upstream("entitlement_system"),
            settings.entitlement_system_url,
            clock,
            cache_ttl_seconds=settings.entitlement_cache_ttl_seconds,
            max_stale_seconds=settings.entitlement_max_stale_seconds,
        ),
        usage=UsageWarehouseClient(upstream("usage_warehouse"), settings.usage_warehouse_url),
        rate_limiter=RateLimiter(clock),
        dispatcher=WebhookDispatcher(
            store,
            webhook_http,
            secrets={WEBHOOK_SECRET_REF: settings.webhook_signing_secret.get_secret_value()},
            clock=clock,
            max_attempts=settings.webhook_max_attempts,
            timeout_seconds=settings.webhook_timeout_seconds,
        ),
        upstream_http=upstream_http,
        webhook_http=webhook_http,
    )


def get_services(request: Request) -> Services:
    return request.app.state.services
