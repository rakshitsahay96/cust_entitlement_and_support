"""Platform API settings, read from the process environment and the repo-root .env file.

Secrets are typed as SecretStr so they are masked in logs, reprs and tracebacks.
Call `.get_secret_value()` only at the point of use.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # extra="ignore": .env also holds keys this service must not read (e.g. OPENAI_API_KEY).
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Secrets (required, no defaults) ---
    jwt_signing_secret: SecretStr
    webhook_signing_secret: SecretStr

    # --- Token validation ---
    jwt_issuer: str = "https://idp.local.example"
    jwt_audience: str = "customer-entitlement-support-api"

    # --- Owned store ---
    database_path: Path = REPO_ROOT / "data" / "platform.db"

    # --- Upstream systems ---
    case_system_url: str = "http://127.0.0.1:8001/case-system"
    entitlement_system_url: str = "http://127.0.0.1:8001/entitlement-system"
    usage_warehouse_url: str = "http://127.0.0.1:8001/usage-warehouse"

    # --- Resilience ---
    upstream_timeout_seconds: float = 2.0
    upstream_max_attempts: int = 3
    upstream_backoff_base_seconds: float = 0.1
    upstream_backoff_max_seconds: float = 1.0
    circuit_failure_threshold: int = 5
    circuit_reset_seconds: float = 15.0
    # Total time an optional enrichment (usage) may take, retries included, before
    # the response is returned without it and marked degraded.
    enrichment_budget_seconds: float = 3.0
    # Entitlement data comes as bulk documents, so it is cached and refreshed.
    entitlement_cache_ttl_seconds: float = 60.0
    # How old a cached copy may be and still be served (marked stale) when a refresh fails.
    entitlement_max_stale_seconds: float = 24 * 3600

    # --- Rate limits (requests per minute, per caller) ---
    rate_limit_per_minute: int = 120
    agent_rate_limit_per_minute: int = 60
    agent_write_limit_per_minute: int = 10

    # --- Request limits and idempotency ---
    max_body_bytes: int = 16_384
    idempotency_ttl_hours: int = 24
    idempotency_lock_seconds: int = 30

    # --- Webhooks ---
    # Where the locally seeded case.escalated subscription delivers. Empty disables seeding.
    webhook_receiver_url: str = "http://127.0.0.1:8001/webhook-receiver/case-escalated"
    webhook_dispatcher_enabled: bool = True
    webhook_dispatch_interval_seconds: float = 1.0
    webhook_timeout_seconds: float = 5.0
    webhook_max_attempts: int = 5

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
