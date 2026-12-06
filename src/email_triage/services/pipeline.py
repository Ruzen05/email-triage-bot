"""End-to-end email triage pipeline orchestrating parsing, scoring, storage, and alerts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import httpx

from email_triage.config import AppConfig, ResolvedLLMProvider
from email_triage.db import Database
from email_triage.models import ParsedEmail, TriagedEmailRecord
from email_triage.services.alerts import dispatch_urgent_alert
from email_triage.services.classifier import classify_and_draft


@dataclass(frozen=True, slots=True)
class TriageItemResult:
    """Per-email outcome inside a triage batch."""

    record: TriagedEmailRecord
    created: bool
    alert_sent: bool
    provider_used: str


@dataclass(frozen=True, slots=True)
class TriageRunSummary:
    """Aggregate metrics for a triage batch run."""

    processed: int
    created_count: int
    skipped_duplicates: int
    urgent_alerts_sent: int
    items: tuple[TriageItemResult, ...]


async def triage_emails(
    emails: Iterable[ParsedEmail],
    db: Database,
    config: AppConfig,
    *,
    send_alerts: bool = True,
    provider_override: ResolvedLLMProvider | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> TriageRunSummary:
    """Classify, persist (deduplicated by `message_uid`), and alert on urgent emails."""
    sender_rules = await db.list_sender_rules()
    items: list[TriageItemResult] = []
    created_count = 0
    skipped_duplicates = 0
    urgent_alerts_sent = 0

    owns_client = http_client is None
    active_client = http_client or httpx.AsyncClient()
    try:
        for email_obj in emails:
            existing = await db.get_by_uid(email_obj.message_uid)
            if existing is not None:
                skipped_duplicates += 1
                items.append(
                    TriageItemResult(
                        record=existing,
                        created=False,
                        alert_sent=False,
                        provider_used="cached",
                    )
                )
                continue

            decision = await classify_and_draft(
                email_obj,
                config,
                sender_rules=sender_rules,
                client=active_client,
                provider_override=provider_override,
            )
            record, created = await db.save_triaged_email(email_obj, decision)
            if created:
                created_count += 1
            else:
                skipped_duplicates += 1

            alert_sent = False
            if created and send_alerts:
                alert_result = await dispatch_urgent_alert(record, config, client=active_client)
                if alert_result.discord_sent or alert_result.telegram_sent:
                    alert_sent = True
                    urgent_alerts_sent += 1

            items.append(
                TriageItemResult(
                    record=record,
                    created=created,
                    alert_sent=alert_sent,
                    provider_used=decision.provider_used,
                )
            )
    finally:
        if owns_client:
            await active_client.aclose()

    return TriageRunSummary(
        processed=len(items),
        created_count=created_count,
        skipped_duplicates=skipped_duplicates,
        urgent_alerts_sent=urgent_alerts_sent,
        items=tuple(items),
    )
