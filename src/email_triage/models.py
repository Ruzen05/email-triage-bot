"""Shared domain models and constants for Email Triage Bot."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Category = Literal[
    "urgent",
    "action_required",
    "billing",
    "meeting",
    "newsletter",
    "fyi",
    "suspicious",
]

EmailStatus = Literal["pending", "reviewed", "archived", "replied"]

VALID_CATEGORIES: tuple[Category, ...] = (
    "urgent",
    "action_required",
    "billing",
    "meeting",
    "newsletter",
    "fyi",
    "suspicious",
)

VALID_STATUSES: tuple[EmailStatus, ...] = (
    "pending",
    "reviewed",
    "archived",
    "replied",
)


@dataclass(frozen=True, slots=True)
class ParsedEmail:
    """Normalized representation of an email parsed from EML, MBOX, JSON, or IMAP."""

    message_uid: str
    sender: str
    subject: str
    received_at: str
    body: str
    reply_to: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    source: str = "file"


@dataclass(frozen=True, slots=True)
class SenderRule:
    """Custom rule matching an email address or domain pattern."""

    pattern: str
    category: Category | None = None
    priority_boost: int = 0
    is_vip: bool = False


@dataclass(frozen=True, slots=True)
class SignalResult:
    """Output of Stage 1 deterministic Signal & Security Scorer."""

    suggested_category: Category
    base_priority: int
    is_vip: bool
    has_reply_to_mismatch: bool
    has_list_unsubscribe: bool
    matched_keywords: tuple[str, ...]
    reasons: tuple[str, ...]
    priority_floor: int = 1
    priority_ceiling: int = 5


@dataclass(frozen=True, slots=True)
class TriageDecision:
    """Final output of Stage 2 LLM Triage & Reply Drafter."""

    category: Category
    priority: int
    is_urgent: bool
    summary: str
    reasons: tuple[str, ...]
    draft_reply: str
    provider_used: str


@dataclass(frozen=True, slots=True)
class TriagedEmailRecord:
    """Persisted triaged email row in SQLite."""

    id: int
    message_uid: str
    sender: str
    subject: str
    received_at: str
    category: Category
    priority: int
    is_urgent: bool
    summary: str
    reasons: tuple[str, ...]
    draft_reply: str
    status: EmailStatus
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize record to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "message_uid": self.message_uid,
            "sender": self.sender,
            "subject": self.subject,
            "received_at": self.received_at,
            "category": self.category,
            "priority": self.priority,
            "is_urgent": self.is_urgent,
            "summary": self.summary,
            "reasons": list(self.reasons),
            "draft_reply": self.draft_reply,
            "status": self.status,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class AlertDispatchResult:
    """Result summary from dispatching urgent alerts."""

    triggered: bool
    discord_sent: bool = False
    telegram_sent: bool = False
    errors: tuple[str, ...] = ()
