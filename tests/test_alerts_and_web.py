"""Tests for urgent alert dispatching and FastAPI web endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from email_triage.config import AppConfig
from email_triage.models import TriagedEmailRecord
from email_triage.services.alerts import dispatch_urgent_alert
from email_triage.web import create_app


@pytest.mark.asyncio
async def test_dispatch_urgent_alerts_discord_and_telegram() -> None:
    captured: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(204 if "discord" in str(request.url) else 200, json={"ok": True})

    config = AppConfig(
        discord_webhook_url="https://discord.com/api/webhooks/123/abc",
        telegram_bot_token="999:token",
        telegram_chat_id="-10042",
        urgent_threshold=4,
    )
    urgent_record = TriagedEmailRecord(
        id=1,
        message_uid="<p0-1@acme.io>",
        sender="oncall@acme.io",
        subject="P0 Database Outage",
        received_at="2026-12-05T14:00:00Z",
        category="urgent",
        priority=5,
        is_urgent=True,
        summary="Primary database unavailable in us-east-1.",
        reasons=("Urgent keywords: outage, p0",),
        draft_reply="Investigating immediately.",
        status="pending",
        created_at="2026-12-05T14:01:00Z",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await dispatch_urgent_alert(urgent_record, config, client=client)

    assert result.triggered is True
    assert result.discord_sent is True
    assert result.telegram_sent is True
    assert result.errors == ()
    assert len(captured) == 2

    non_urgent = TriagedEmailRecord(
        id=2,
        message_uid="<fyi-2@acme.io>",
        sender="digest@news.io",
        subject="Weekly Digest",
        received_at="2026-12-05T09:00:00Z",
        category="newsletter",
        priority=1,
        is_urgent=False,
        summary="Newsletter",
        reasons=("Newsletter marker detected",),
        draft_reply="",
        status="pending",
        created_at="2026-12-05T09:01:00Z",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        skipped = await dispatch_urgent_alert(non_urgent, config, client=client)
    assert skipped.triggered is False
    assert skipped.discord_sent is False
    assert skipped.telegram_sent is False


def test_fastapi_web_inbox_endpoints(tmp_path: Path) -> None:
    alert_calls: list[str] = []

    def mock_transport(request: httpx.Request) -> httpx.Response:
        alert_calls.append(str(request.url))
        return httpx.Response(204)

    config = AppConfig(
        database_path=tmp_path / "web.db",
        llm_provider="heuristic",
        discord_webhook_url="https://discord.com/api/webhooks/test/hook",
        urgent_threshold=4,
    )
    app = create_app(config=config, transport=httpx.MockTransport(mock_transport))

    with TestClient(app) as client:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"

        ui_resp = client.get("/")
        assert ui_resp.status_code == 200
        assert "Email Triage Inbox" in ui_resp.text

        triage_resp = client.post(
            "/api/triage",
            json={
                "sender": "oncall@acme.io",
                "subject": "P0: Production outage on checkout",
                "body": "Checkout service has an active outage and incident bridge is open.",
            },
        )
        assert triage_resp.status_code == 200
        body = triage_resp.json()
        assert body["created"] is True
        assert body["alert_sent"] is True
        assert body["email"]["category"] == "urgent"
        assert body["email"]["priority"] == 5
        email_id = body["email"]["id"]
        assert len(alert_calls) == 1

        list_resp = client.get("/api/emails", params={"urgent_only": "true"})
        assert list_resp.status_code == 200
        assert list_resp.json()["count"] == 1

        status_resp = client.post(
            f"/api/emails/{email_id}/status",
            json={"status": "replied", "draft_reply": "Custom approved reply."},
        )
        assert status_resp.status_code == 200
        assert status_resp.json()["email"]["status"] == "replied"
        assert status_resp.json()["email"]["draft_reply"] == "Custom approved reply."

        stats_resp = client.get("/api/stats")
        assert stats_resp.status_code == 200
        stats = stats_resp.json()
        assert stats["total"] == 1
        assert stats["urgent_count"] == 1
        assert stats["replied_count"] == 1
