"""Urgent alert dispatchers for Discord webhooks and Telegram Bot API."""

from __future__ import annotations

import httpx

from email_triage.config import AppConfig
from email_triage.models import AlertDispatchResult, TriagedEmailRecord


def _build_discord_payload(record: TriagedEmailRecord) -> dict[str, object]:
    reasons_text = (
        "\n".join(f"- {reason}" for reason in record.reasons) or "- Priority threshold met"
    )
    return {
        "username": "Email Triage Bot",
        "embeds": [
            {
                "title": f"[P{record.priority}] {record.subject}",
                "description": record.summary,
                "color": 0xEF4444 if record.priority >= 5 else 0xF59E0B,
                "fields": [
                    {"name": "Sender", "value": record.sender or "Unknown", "inline": True},
                    {"name": "Category", "value": record.category, "inline": True},
                    {"name": "Priority", "value": f"{record.priority}/5", "inline": True},
                    {"name": "Signals", "value": reasons_text[:1024], "inline": False},
                ],
                "footer": {"text": f"Record #{record.id} | UID: {record.message_uid}"},
            }
        ],
    }


def _build_telegram_text(record: TriagedEmailRecord) -> str:
    reasons_text = "; ".join(record.reasons[:4]) if record.reasons else "Priority threshold met"
    return (
        f"URGENT EMAIL [P{record.priority}/5 | {record.category}]\n"
        f"From: {record.sender}\n"
        f"Subject: {record.subject}\n"
        f"Summary: {record.summary}\n"
        f"Signals: {reasons_text}"
    )


async def dispatch_urgent_alert(
    record: TriagedEmailRecord,
    config: AppConfig,
    *,
    client: httpx.AsyncClient | None = None,
) -> AlertDispatchResult:
    """Send Discord and/or Telegram alerts when an email meets urgent criteria."""
    if not (record.is_urgent or record.priority >= config.urgent_threshold):
        return AlertDispatchResult(triggered=False)

    if not (config.discord_configured or config.telegram_configured):
        return AlertDispatchResult(triggered=True)

    owns_client = client is None
    active_client = client or httpx.AsyncClient()
    discord_sent = False
    telegram_sent = False
    errors: list[str] = []

    try:
        if config.discord_configured:
            try:
                resp = await active_client.post(
                    config.discord_webhook_url,
                    json=_build_discord_payload(record),
                    timeout=10.0,
                )
                resp.raise_for_status()
                discord_sent = True
            except httpx.HTTPError as exc:
                errors.append(f"Discord alert failed: {exc}")

        if config.telegram_configured:
            try:
                url = f"https://api.telegram.org/bot{config.telegram_bot_token}/sendMessage"
                resp = await active_client.post(
                    url,
                    json={
                        "chat_id": config.telegram_chat_id,
                        "text": _build_telegram_text(record),
                    },
                    timeout=10.0,
                )
                resp.raise_for_status()
                telegram_sent = True
            except httpx.HTTPError as exc:
                errors.append(f"Telegram alert failed: {exc}")

        return AlertDispatchResult(
            triggered=True,
            discord_sent=discord_sent,
            telegram_sent=telegram_sent,
            errors=tuple(errors),
        )
    finally:
        if owns_client:
            await active_client.aclose()
