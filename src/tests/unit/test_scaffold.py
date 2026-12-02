"""Checks that the scaffold is wired correctly: settings, secret masking, app start-up."""

import pytest
from pydantic import ValidationError

from platform_api.config import Settings, get_settings
from support_copilot_mcp.config import McpSettings
from tests.harness import Stack


@pytest.fixture
def secrets_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SIGNING_SECRET", "jwt-test-secret")
    monkeypatch.setenv("WEBHOOK_SIGNING_SECRET", "webhook-test-secret")
    get_settings.cache_clear()


def test_settings_read_secrets_from_environment(secrets_env: None) -> None:
    settings = Settings(_env_file=None)

    assert settings.jwt_signing_secret.get_secret_value() == "jwt-test-secret"
    assert settings.webhook_signing_secret.get_secret_value() == "webhook-test-secret"


def test_settings_do_not_leak_secrets_in_repr(secrets_env: None) -> None:
    settings = Settings(_env_file=None)

    assert "jwt-test-secret" not in repr(settings)
    assert "webhook-test-secret" not in repr(settings)


def test_settings_fail_when_a_required_secret_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SIGNING_SECRET", raising=False)
    monkeypatch.delenv("WEBHOOK_SIGNING_SECRET", raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_platform_settings_do_not_expose_the_openai_key(
    secrets_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    assert not hasattr(Settings(_env_file=None), "openai_api_key")


def test_mcp_settings_read_the_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings = McpSettings(_env_file=None)

    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(settings)


def test_health_endpoint(stack: Stack) -> None:
    response = stack.api.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_the_hand_written_contract_is_served(stack: Stack) -> None:
    response = stack.api.get("/openapi.yaml")

    assert response.status_code == 200
    assert response.text.startswith("openapi: 3.1.0")
