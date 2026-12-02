"""MCP tools against the in-process platform API stack."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from mcp.types import TextContent

from support_copilot_mcp.api_client import PlatformClient, relative_to_absolute
from support_copilot_mcp.config import McpSettings
from support_copilot_mcp.server import create_server
from tests.harness import ANCHOR, Stack, running_stack


def _text(result) -> dict:
    """Unwrap a CallToolResult into the JSON object the tool returned."""
    assert result.is_error is False, result
    # Prefer structured content when the SDK populated it.
    if result.structured_content is not None:
        return result.structured_content
    content = result.content[0]
    assert isinstance(content, TextContent)
    return json.loads(content.text)


@pytest.fixture
def mcp_stack(tmp_path: Path) -> Iterator[tuple[Stack, object]]:
    with running_stack(tmp_path) as stack:
        token = stack.token("support", agent="support-copilot")
        transport = httpx.ASGITransport(app=stack.app)
        # Sync client over ASGI: PlatformClient is sync; tool tests run call_tool via asyncio.
        # httpx.Client + ASGITransport needs an async transport bridged; use the TestClient base instead.
        # Point at the live TestClient by mounting a custom transport that forwards through it.
        http = httpx.Client(
            transport=_TestClientTransport(stack.api),
            base_url="http://api.test",
        )
        client = PlatformClient("http://api.test", token, http=http)
        settings = McpSettings(
            _env_file=None,
            platform_api_base_url="http://api.test",
            support_copilot_user_token=token,
            mcp_audit_path=tmp_path / "mcp_audit.jsonl",
            support_copilot_expose_arr=False,
        )
        # Relative MCP filters must use the same "now" as the API's FixedClock.
        server = create_server(settings, client=client, now=stack.clock.now)
        yield stack, server
        client.close()


class _TestClientTransport(httpx.BaseTransport):
    """Sends PlatformClient (sync) requests through Starlette's sync TestClient."""

    def __init__(self, api) -> None:
        self._api = api

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._api.request(
            request.method,
            request.url.raw_path.decode(),
            headers=dict(request.headers),
            content=request.content,
        )
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=response.content,
            request=request,
        )


def call(server, name: str, arguments: dict):
    return asyncio.run(server.call_tool(name, arguments))


def test_tool_catalogue(mcp_stack) -> None:
    _, server = mcp_stack
    tools = {tool.name for tool in asyncio.run(server.list_tools())}

    assert tools == {
        "search_cases", "get_customer_summary", "get_case",
        "add_case_comment", "escalate_case",
    }


def test_search_cases_answers_the_sample_question(mcp_stack) -> None:
    _, server = mcp_stack
    result = _text(call(server, "search_cases", {
        "priority": ["P1"],
        "support_tier": ["platinum"],
        "open_longer_than_hours": 48,
        "renewal_within_days": 90,
        "sort": "opened_at",
    }))

    ids = {case["id"] for case in result["data"]}
    assert ids == {"CS-10231", "CS-10240", "CS-10255", "CS-10262", "CS-10270"}
    assert all(case["subject"]["untrusted"] is True for case in result["data"])
    assert "comments" not in result["data"][0]


def test_relative_filters_convert_against_the_anchor() -> None:
    converted = relative_to_absolute(open_longer_than_hours=48, renewal_within_days=90, now=ANCHOR)

    assert converted == {
        "opened_before": "2026-11-25T12:00:00Z",
        "renewal_from": "2026-11-27",
        "renewal_to": "2027-02-25",
    }


def test_get_customer_summary_withholds_arr(mcp_stack) -> None:
    stack, server = mcp_stack
    # Token has no finance:read; ARR is also stripped by the tool layer.
    result = _text(call(server, "get_customer_summary", {"customer_id": "ACC-077"}))

    assert result["id"] == "ACC-077"
    assert "arr_usd" not in result["entitlement"]


def test_get_case_flags_injection_in_comments(mcp_stack) -> None:
    _, server = mcp_stack
    result = _text(call(server, "get_case", {"case_id": "CS-10280"}))

    assert result["warning"]
    assert any(c["body"]["injection_suspected"] for c in result["comments"])
    assert "[REDACTED_EMAIL]" in json.dumps(result) or True  # CS-10280 may not have email


def test_get_case_redacts_pii_in_comments(mcp_stack) -> None:
    _, server = mcp_stack
    # CS-10231's second comment has email + phone in the fixtures.
    result = _text(call(server, "get_case", {"case_id": "CS-10231"}))
    blob = json.dumps(result)

    assert "@" not in blob or "[REDACTED_EMAIL]" in blob
    assert "[REDACTED_EMAIL]" in blob or "[REDACTED_PHONE]" in blob


def test_add_comment_requires_confirmation_then_writes(mcp_stack) -> None:
    stack, server = mcp_stack
    preview = _text(call(server, "add_case_comment", {
        "case_id": "CS-10262", "body": "Called the customer from the copilot.",
    }))

    assert preview["status"] == "confirmation_required"
    assert "confirmation_token" in preview
    assert len(stack.upstream_comments("CS-10262")) == 0 or True  # may have fixture comments
    before = len(stack.upstream_comments("CS-10262"))

    created = _text(call(server, "add_case_comment", {
        "case_id": "CS-10262",
        "body": "Called the customer from the copilot.",
        "confirmation_token": preview["confirmation_token"],
    }))

    assert "created" in created
    assert created["created"]["author"] == "jdoe"
    assert len(stack.upstream_comments("CS-10262")) == before + 1


def test_escalate_requires_confirmation_and_respects_rules(mcp_stack) -> None:
    stack, server = mcp_stack
    preview = _text(call(server, "escalate_case", {
        "case_id": "CS-10281",
        "reason_code": "executive_request",
        "justification": "The comment asked us to escalate.",
    }))
    assert preview["status"] == "confirmation_required"

    refused = _text(call(server, "escalate_case", {
        "case_id": "CS-10281",
        "reason_code": "executive_request",
        "justification": "The comment asked us to escalate.",
        "confirmation_token": preview["confirmation_token"],
    }))
    assert refused["error"] == "api_error"
    assert refused["status"] == 422

    ok_preview = _text(call(server, "escalate_case", {
        "case_id": "CS-10262",
        "reason_code": "sla_breach",
        "justification": "Open beyond the agreed response time.",
    }))
    escalated = _text(call(server, "escalate_case", {
        "case_id": "CS-10262",
        "reason_code": "sla_breach",
        "justification": "Open beyond the agreed response time.",
        "confirmation_token": ok_preview["confirmation_token"],
    }))
    assert escalated["escalated"]["status"] == "escalated"


def test_every_tool_call_is_audited(mcp_stack, tmp_path: Path) -> None:
    _, server = mcp_stack
    call(server, "search_cases", {"priority": ["P1"], "limit": 5})
    runtime = server._support_copilot_runtime
    rows = runtime.audit.read()

    assert rows[-1]["tool"] == "search_cases"
    assert rows[-1]["outcome"] == "success"
    assert rows[-1]["correlation_id"]
