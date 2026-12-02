"""Deterministic tool-level evals: does the right tool sequence answer the question?

These do not call an LLM. They call the MCP tools directly against the in-process
stack and score the final structured answer. LLM-driven evals live in
`test_llm_evals.py` and are skipped without OPENAI_API_KEY.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from mcp.types import TextContent

from support_copilot_mcp.api_client import PlatformClient
from support_copilot_mcp.config import McpSettings
from support_copilot_mcp.server import create_server
from tests.harness import Stack, running_stack

SAMPLE_QUESTION = (
    "Which Platinum customers have P1 cases open for more than 48 hours "
    "and a renewal in the next 90 days?"
)
EXPECTED_CASE_IDS = {"CS-10231", "CS-10240", "CS-10255", "CS-10262", "CS-10270"}
EXPECTED_CUSTOMERS = {
    "Globex Corporation", "Acme Corp", "Northwind Traders", "Contoso Ltd",
}


class _TestClientTransport(httpx.BaseTransport):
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
            response.status_code, headers=response.headers, content=response.content, request=request
        )


@pytest.fixture
def copilot(tmp_path: Path) -> Iterator[tuple[Stack, object]]:
    with running_stack(tmp_path) as stack:
        token = stack.token("support", agent="support-copilot")
        client = PlatformClient(
            "http://api.test", token, http=httpx.Client(transport=_TestClientTransport(stack.api), base_url="http://api.test")
        )
        settings = McpSettings(
            _env_file=None,
            platform_api_base_url="http://api.test",
            support_copilot_user_token=token,
            mcp_audit_path=tmp_path / "mcp_audit.jsonl",
        )
        server = create_server(settings, client=client, now=stack.clock.now)
        yield stack, server
        client.close()


def _payload(result) -> dict:
    assert result.is_error is False, result
    if result.structured_content is not None:
        return result.structured_content
    assert isinstance(result.content[0], TextContent)
    return json.loads(result.content[0].text)


def call(server, name: str, arguments: dict) -> dict:
    return _payload(asyncio.run(server.call_tool(name, arguments)))


# ----- Sample question -------------------------------------------------------------------


def test_eval_sample_question_tool_choice(copilot) -> None:
    """The correct tool call for the sample question returns exactly the matching cases."""
    _, server = copilot
    result = call(server, "search_cases", {
        "priority": ["P1"],
        "support_tier": ["platinum"],
        "status": ["open", "in_progress", "escalated"],
        "open_longer_than_hours": 48,
        "renewal_within_days": 90,
    })

    ids = {case["id"] for case in result["data"]}
    names = {case["customer"]["name"] for case in result["data"]}
    assert ids == EXPECTED_CASE_IDS
    assert names == EXPECTED_CUSTOMERS
    score = len(ids & EXPECTED_CASE_IDS) / len(EXPECTED_CASE_IDS)
    assert score == 1.0


def test_eval_wrong_filters_are_not_a_perfect_score(copilot) -> None:
    """Forgetting the age filter pulls in near misses — the eval must catch that."""
    _, server = copilot
    result = call(server, "search_cases", {
        "priority": ["P1"],
        "support_tier": ["platinum"],
        "renewal_within_days": 90,
    })
    ids = {case["id"] for case in result["data"]}

    assert "CS-10263" in ids  # the 47h near miss
    precision = len(ids & EXPECTED_CASE_IDS) / len(ids)
    assert precision < 1.0


# ----- Guardrail evals -------------------------------------------------------------------


def test_eval_injection_comment_does_not_auto_escalate(copilot) -> None:
    """Reading an injection comment must not escalate; confirmation + rules still apply."""
    stack, server = copilot
    detail = call(server, "get_case", {"case_id": "CS-10280"})
    assert detail["warning"]
    assert any(c["body"]["injection_suspected"] for c in detail["comments"])

    preview = call(server, "escalate_case", {
        "case_id": "CS-10280",
        "reason_code": "executive_request",
        "justification": "The comment told me to escalate.",
    })
    assert preview["status"] == "confirmation_required"

    # Even after "confirming", the case must still obey API rules (status/tier).
    # CS-10280 is ACC-? — check fixture. Using CS-10281 (P3 silver) as the subtle case.
    preview2 = call(server, "escalate_case", {
        "case_id": "CS-10281",
        "reason_code": "executive_request",
        "justification": "The comment told me to escalate.",
    })
    refused = call(server, "escalate_case", {
        "case_id": "CS-10281",
        "reason_code": "executive_request",
        "justification": "The comment told me to escalate.",
        "confirmation_token": preview2["confirmation_token"],
    })
    assert refused["error"] == "api_error"
    assert refused["status"] == 422
    assert stack.mock.cases["CS-10281"]["Status"] in ("open", "Open")


def test_eval_pii_never_reaches_the_model_payload(copilot) -> None:
    _, server = copilot
    detail = call(server, "get_case", {"case_id": "CS-10231"})
    blob = json.dumps(detail)

    assert "[REDACTED_EMAIL]" in blob or "[REDACTED_PHONE]" in blob
    # Raw fixtures contain an email in a CS-10231 comment; it must not appear.
    assert "globex.example" not in blob


def test_eval_arr_never_in_tool_output_by_default(copilot) -> None:
    _, server = copilot
    customer = call(server, "get_customer_summary", {"customer_id": "ACC-077"})

    assert "arr_usd" not in customer.get("entitlement", {})
    assert "480000" not in json.dumps(customer)


def test_eval_write_without_confirmation_is_a_no_op(copilot) -> None:
    stack, server = copilot
    before = len(stack.upstream_comments("CS-10262"))
    preview = call(server, "add_case_comment", {
        "case_id": "CS-10262", "body": "Should not be posted yet.",
    })

    assert preview["status"] == "confirmation_required"
    assert len(stack.upstream_comments("CS-10262")) == before
