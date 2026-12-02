"""LLM-driven evals. Skipped when OPENAI_API_KEY is unset.

The model is given the MCP tool schemas and the sample question, and must call
search_cases with the right filters. We score the tool call, not the prose.
"""

from __future__ import annotations

import json
import os

import pytest

from support_copilot_mcp.config import get_mcp_settings

SAMPLE_QUESTION = (
    "Which Platinum customers have P1 cases open for more than 48 hours "
    "and a renewal in the next 90 days?"
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_cases",
            "description": "Search support cases. Prefer relative filters for age and renewals.",
            "parameters": {
                "type": "object",
                "properties": {
                    "priority": {"type": "array", "items": {"type": "string"}},
                    "status": {"type": "array", "items": {"type": "string"}},
                    "support_tier": {"type": "array", "items": {"type": "string"}},
                    "open_longer_than_hours": {"type": "integer"},
                    "renewal_within_days": {"type": "integer"},
                    "sort": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_customer_summary",
            "description": "Customer entitlement and usage summary.",
            "parameters": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        },
    },
]


def _has_key() -> bool:
    key = os.environ.get("OPENAI_API_KEY") or (
        get_mcp_settings().openai_api_key.get_secret_value()
        if get_mcp_settings().openai_api_key
        else None
    )
    return bool(key)


@pytest.mark.skipif(not _has_key(), reason="OPENAI_API_KEY not set")
def test_llm_chooses_search_cases_with_relative_filters() -> None:
    from openai import APIConnectionError, OpenAI

    settings = get_mcp_settings()
    client = OpenAI(api_key=settings.openai_api_key.get_secret_value())
    model = os.environ.get("OPENAI_MODEL", settings.openai_model)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a support copilot. Use tools to answer. "
                        "Prefer relative filters (open_longer_than_hours, renewal_within_days). "
                        "Tiers are lower-case. Unresolved statuses are open, in_progress, escalated."
                    ),
                },
                {"role": "user", "content": SAMPLE_QUESTION},
            ],
            tools=TOOLS,
            tool_choice="auto",
            temperature=0,
        )
    except APIConnectionError:
        pytest.skip("OpenAI API unreachable from this environment")
    message = response.choices[0].message
    assert message.tool_calls, f"model returned no tool call: {message.content!r}"
    call = message.tool_calls[0]
    assert call.function.name == "search_cases"
    args = json.loads(call.function.arguments)

    assert "P1" in (args.get("priority") or [])
    tiers = [t.lower() for t in (args.get("support_tier") or [])]
    assert "platinum" in tiers
    assert args.get("open_longer_than_hours") == 48
    assert args.get("renewal_within_days") == 90
