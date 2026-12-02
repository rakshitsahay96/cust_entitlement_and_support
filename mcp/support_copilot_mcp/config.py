"""MCP server, demo and eval settings.

The OpenAI key is optional and used only by the demo/evals. The server itself
needs a delegated user token (`SUPPORT_COPILOT_USER_TOKEN`) so every tool call
is attributable to a real principal with real scopes.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"

    platform_api_base_url: str = "http://127.0.0.1:8000"
    # Delegated access token for the user the copilot acts for. Must carry an
    # `act` claim naming this agent (minted by `make token AGENT=support-copilot`).
    support_copilot_user_token: SecretStr | None = None

    # ARR is never returned by tools unless explicitly opted in, even if the
    # token has finance:read. Opt-in is for a deliberate finance-copilot demo.
    support_copilot_expose_arr: bool = False

    agent_name: str = "support-copilot"
    mcp_audit_path: Path = REPO_ROOT / "data" / "mcp_audit.jsonl"
    mcp_rate_limit_per_minute: int = 30
    mcp_write_limit_per_minute: int = 5
    mcp_max_output_chars: int = 8_000
    mcp_max_comment_chars: int = 500
    mcp_confirmation_ttl_seconds: int = 120


@lru_cache
def get_mcp_settings() -> McpSettings:
    return McpSettings()
