"""Entry point for running the mocks as a server: `uvicorn mocks.main:app`."""

from mocks.app import create_mock_app
from platform_api.config import get_settings

app = create_mock_app(webhook_secret=get_settings().webhook_signing_secret.get_secret_value())
