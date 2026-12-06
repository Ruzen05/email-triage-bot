"""Service modules for email parsing, classification, alerting, and orchestration."""

from email_triage.services.alerts import dispatch_urgent_alert
from email_triage.services.classifier import (
    classify_and_draft,
    fetch_imap_unread,
    load_emails_from_path,
    parse_eml_bytes,
    parse_eml_file,
    parse_json_payload,
    parse_mbox_file,
    save_imap_draft,
    score_signals,
)
from email_triage.services.pipeline import TriageRunSummary, triage_emails

__all__ = [
    "TriageRunSummary",
    "classify_and_draft",
    "dispatch_urgent_alert",
    "fetch_imap_unread",
    "load_emails_from_path",
    "parse_eml_bytes",
    "parse_eml_file",
    "parse_json_payload",
    "parse_mbox_file",
    "save_imap_draft",
    "score_signals",
    "triage_emails",
]
