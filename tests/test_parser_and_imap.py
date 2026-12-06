"""Tests for EML/MBOX/JSON parsing, security signals, deduplication, and IMAP fetching."""

from __future__ import annotations

import mailbox
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from email_triage.config import AppConfig
from email_triage.db import Database
from email_triage.services.classifier import (
    fetch_imap_unread,
    load_emails_from_path,
    parse_eml_bytes,
    parse_mbox_file,
    save_imap_draft,
    score_signals,
)
from email_triage.services.pipeline import triage_emails


def test_parse_eml_and_detect_list_unsubscribe() -> None:
    raw = (
        b"From: Weekly News <news@example.org>\r\n"
        b"To: user@acme.io\r\n"
        b"Subject: Weekly Roundup\r\n"
        b"Message-ID: <news-123@example.org>\r\n"
        b"List-Unsubscribe: <https://example.org/unsub>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Here are this week's links. Click unsubscribe anytime.\r\n"
    )
    parsed = parse_eml_bytes(raw)
    assert parsed.message_uid == "<news-123@example.org>"
    assert parsed.sender == "Weekly News <news@example.org>"

    signals = score_signals(parsed, AppConfig())
    assert signals.has_list_unsubscribe is True
    assert signals.suggested_category == "newsletter"


def test_detect_reply_to_domain_mismatch() -> None:
    raw = (
        b"From: Billing <billing@trusted-corp.com>\r\n"
        b"Reply-To: attacker@evil-lookalike.xyz\r\n"
        b"Subject: Action needed\r\n"
        b"Message-ID: <phish-999@trusted-corp.com>\r\n\r\n"
        b"Please reply with your credentials.\r\n"
    )
    parsed = parse_eml_bytes(raw)
    signals = score_signals(parsed, AppConfig())
    assert signals.has_reply_to_mismatch is True
    assert signals.suggested_category == "suspicious"
    assert any("Reply-To domain mismatch" in r for r in signals.reasons)


def test_parse_mbox_archive(tmp_path: Path) -> None:
    mbox_path = tmp_path / "inbox.mbox"
    box = mailbox.mbox(str(mbox_path))
    for idx in range(2):
        msg = EmailMessage()
        msg["From"] = f"sender{idx}@example.com"
        msg["To"] = "team@acme.io"
        msg["Subject"] = f"Subject {idx}"
        msg["Message-ID"] = f"<mbox-{idx}@example.com>"
        msg.set_content(f"Message body {idx}")
        box.add(msg)
    box.flush()
    box.close()

    parsed = parse_mbox_file(mbox_path)
    assert len(parsed) == 2
    assert parsed[0].message_uid == "<mbox-0@example.com>"
    assert parsed[1].subject == "Subject 1"


@pytest.mark.asyncio
async def test_sqlite_deduplication_and_samples(tmp_path: Path) -> None:
    samples_dir = Path(__file__).resolve().parent.parent / "samples"
    emails = load_emails_from_path(samples_dir)
    assert len(emails) >= 4

    db = Database(tmp_path / "triage.db")
    await db.initialize()
    try:
        config = AppConfig(database_path=tmp_path / "triage.db", llm_provider="heuristic")
        first_run = await triage_emails(emails, db, config, send_alerts=False)
        assert first_run.created_count == len(emails)
        assert first_run.skipped_duplicates == 0

        second_run = await triage_emails(emails, db, config, send_alerts=False)
        assert second_run.created_count == 0
        assert second_run.skipped_duplicates == len(emails)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_fetch_imap_unread_and_save_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_msg = (
        b"From: client@partner.com\r\n"
        b"Subject: Urgent deadline tomorrow\r\n"
        b"Message-ID: <imap-uid-42@partner.com>\r\n\r\n"
        b"Can you confirm the deadline?\r\n"
    )

    fake_client = MagicMock()
    fake_client.login.return_value = ("OK", [b"Logged in"])
    fake_client.select.return_value = ("OK", [b"1"])
    fake_client.uid.side_effect = [
        ("OK", [b"42"]),
        ("OK", [(b"42 (BODY[] {120})", raw_msg)]),
    ]
    fake_client.append.return_value = ("OK", [b"APPENDUID 1 99"])

    monkeypatch.setattr("imaplib.IMAP4_SSL", MagicMock(return_value=fake_client))

    config = AppConfig(
        imap_host="imap.example.com",
        imap_port=993,
        imap_user="bot@example.com",
        imap_password="secret",
    )

    messages = await fetch_imap_unread(config, limit=10)
    assert len(messages) == 1
    assert messages[0].message_uid == "<imap-uid-42@partner.com>"
    assert "Urgent deadline" in messages[0].subject

    draft_saved = await save_imap_draft(
        config,
        to_addr="client@partner.com",
        subject="Urgent deadline tomorrow",
        body="Confirmed, we are on track.",
        in_reply_to="<imap-uid-42@partner.com>",
    )
    assert draft_saved is True
    assert fake_client.append.called
