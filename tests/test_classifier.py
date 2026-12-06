"""Tests for two-stage classifier across Ollama, Gemini, OpenAI, and heuristic modes."""

from __future__ import annotations

import json

import httpx
import pytest

from email_triage.config import AppConfig
from email_triage.models import ParsedEmail, SenderRule
from email_triage.services.classifier import classify_and_draft


def _make_email(
    *,
    uid: str = "<test-1@acme.io>",
    sender: str = "Alice <alice@client.com>",
    subject: str = "Please review Q1 proposal",
    body: str = "Could you review the proposal and confirm by tomorrow?",
    reply_to: str = "",
    headers: dict[str, str] | None = None,
) -> ParsedEmail:
    return ParsedEmail(
        message_uid=uid,
        sender=sender,
        subject=subject,
        received_at="2026-12-05T12:00:00Z",
        body=body,
        reply_to=reply_to,
        headers=headers or {},
    )


@pytest.mark.asyncio
async def test_ollama_provider_classification() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "category": "action_required",
                            "priority": 4,
                            "summary": "Client requests Q1 proposal review by tomorrow.",
                            "reasons": ["Explicit review request with deadline"],
                            "draft_reply": "Hi Alice,\n\nI will review the Q1 proposal today.",
                        }
                    )
                }
            },
        )

    config = AppConfig(llm_provider="ollama", ollama_base_url="http://ollama.local:11434")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        decision = await classify_and_draft(_make_email(), config, client=client)

    assert decision.provider_used == "ollama"
    assert decision.category == "action_required"
    assert decision.priority == 4
    assert decision.is_urgent is True
    assert "Q1 proposal" in decision.draft_reply


@pytest.mark.asyncio
async def test_gemini_provider_classification() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "generativelanguage.googleapis.com" in str(request.url)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "category": "billing",
                                            "priority": 3,
                                            "summary": "Monthly invoice notice.",
                                            "reasons": ["Invoice details included"],
                                            "draft_reply": "Thank you, routed to AP.",
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    config = AppConfig(llm_provider="gemini", gemini_api_key="test-gemini-key")
    email_obj = _make_email(
        sender="billing@vendor.com",
        subject="Invoice #421",
        body="Amount due: $250",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        decision = await classify_and_draft(email_obj, config, client=client)

    assert decision.provider_used == "gemini"
    assert decision.category == "billing"
    assert decision.priority == 3
    assert decision.draft_reply == "Thank you, routed to AP."


@pytest.mark.asyncio
async def test_openai_provider_classification_and_newsletter_no_reply_guardrail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["Authorization"] == "Bearer sk-test"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "category": "newsletter",
                                    "priority": 2,
                                    "summary": "Weekly engineering digest.",
                                    "reasons": ["Digest newsletter"],
                                    "draft_reply": "Thanks for sending this!",
                                }
                            )
                        }
                    }
                ]
            },
        )

    config = AppConfig(llm_provider="openai", openai_api_key="sk-test")
    newsletter = _make_email(
        sender="digest@devnews.io",
        subject="Issue 99",
        body="Top articles this week. Unsubscribe here.",
        headers={"list-unsubscribe": "<https://devnews.io/unsub>"},
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        decision = await classify_and_draft(newsletter, config, client=client)

    assert decision.provider_used == "openai"
    assert decision.category == "newsletter"
    assert decision.draft_reply == ""


@pytest.mark.asyncio
async def test_heuristic_fallback_on_llm_error_and_vip_priority_boost() -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "upstream unavailable"})

    config = AppConfig(
        llm_provider="openai",
        openai_api_key="sk-test",
        vip_senders=("@vip-client.com",),
    )
    vip_email = _make_email(
        sender="CEO <ceo@vip-client.com>",
        subject="Quick note on launch",
        body="Please confirm our Monday launch checklist.",
    )
    extra_rule = SenderRule(pattern="@vip-client.com", priority_boost=1, is_vip=True)

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as client:
        decision = await classify_and_draft(
            vip_email,
            config,
            sender_rules=[extra_rule],
            client=client,
        )

    assert decision.provider_used == "heuristic"
    assert decision.priority >= 4
    assert decision.is_urgent is True
    assert any("VIP sender matched" in reason for reason in decision.reasons)
    assert "CEO" in decision.draft_reply
