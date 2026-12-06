"""Email parsing, IMAP integration, deterministic signal scoring, and LLM triage."""

from __future__ import annotations

import asyncio
import contextlib
import email
import hashlib
import html
import imaplib
import json
import mailbox
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from email_triage.config import AppConfig, ResolvedLLMProvider
from email_triage.models import (
    VALID_CATEGORIES,
    Category,
    ParsedEmail,
    SenderRule,
    SignalResult,
    TriageDecision,
)

URGENT_KEYWORDS: tuple[str, ...] = (
    "outage",
    "p0",
    "sev0",
    "sev1",
    "incident",
    "overdue",
    "security alert",
    "expiring today",
    "deadline",
    "production down",
    "critical alert",
    "immediate action",
)

SUSPICIOUS_KEYWORDS: tuple[str, ...] = (
    "verify your account",
    "account suspended",
    "unauthorized login",
    "confirm your password",
    "wire transfer",
    "gift card",
    "click here immediately",
    "reset your password immediately",
    "update payment details immediately",
)

BILLING_KEYWORDS: tuple[str, ...] = (
    "invoice",
    "payment due",
    "amount due",
    "billing",
    "receipt",
    "overdue",
    "subscription",
    "billing statement",
    "account statement",
    "remittance",
)

MEETING_KEYWORDS: tuple[str, ...] = (
    "meeting",
    "calendar",
    "invite",
    "invitation",
    "rsvp",
    "zoom",
    "google meet",
    "microsoft teams",
    "agenda",
    "reschedule",
)

ACTION_KEYWORDS: tuple[str, ...] = (
    "please review",
    "approval",
    "approve",
    "confirm",
    "proposal",
    "sow",
    "deliverable",
    "sign off",
    "let me know",
    "by tomorrow",
    "by eod",
    "action required",
    "follow up",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _strip_html(raw_html: str) -> str:
    without_style = re.sub(
        r"<(script|style)[^>]*>.*?</\1>",
        " ",
        raw_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = _HTML_TAG_RE.sub(" ", without_style)
    return _WHITESPACE_RE.sub(" ", html.unescape(text)).strip()


def _extract_email_address(header_value: str) -> str:
    _, addr = parseaddr(header_value or "")
    return addr.strip().lower()


def _extract_domain(email_addr: str) -> str:
    if "@" not in email_addr:
        return ""
    return email_addr.rsplit("@", 1)[1].strip().lower()


def _extract_sender_name(header_value: str) -> str:
    name, addr = parseaddr(header_value or "")
    if name.strip():
        return name.strip()
    if "@" in addr:
        return addr.split("@", 1)[0].replace(".", " ").replace("_", " ").title()
    return "there"


def _normalize_date(raw_date: str | None) -> str:
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        except (TypeError, ValueError):
            return raw_date.strip()
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _extract_body(msg: EmailMessage) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            try:
                content = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                content = payload.decode(charset, errors="replace")
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content.strip())
            elif ctype == "text/html":
                html_parts.append(_strip_html(content))
    else:
        try:
            content = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace")
        if isinstance(content, str):
            if msg.get_content_type() == "text/html":
                html_parts.append(_strip_html(content))
            else:
                plain_parts.append(content.strip())

    body = "\n\n".join(part for part in plain_parts if part)
    if not body:
        body = "\n\n".join(part for part in html_parts if part)
    return body.strip()


def _stable_uid(sender: str, subject: str, received_at: str, body: str) -> str:
    digest = hashlib.sha256(f"{sender}|{subject}|{received_at}|{body[:512]}".encode()).hexdigest()[
        :20
    ]
    return f"sha256:{digest}"


def parse_eml_bytes(
    raw: bytes,
    *,
    fallback_uid: str | None = None,
    source: str = "eml",
) -> ParsedEmail:
    """Parse raw RFC-5322 bytes into a normalized `ParsedEmail`."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    sender = str(msg.get("From", "")).strip()
    subject = str(msg.get("Subject", "(no subject)")).strip() or "(no subject)"
    received_at = _normalize_date(msg.get("Date"))
    reply_to = str(msg.get("Reply-To", "")).strip()
    body = _extract_body(msg)

    headers: dict[str, str] = {}
    for key, value in msg.items():
        lower_key = key.lower()
        if lower_key not in headers:
            headers[lower_key] = str(value).strip()

    message_id = headers.get("message-id", "").strip()
    uid = message_id or fallback_uid or _stable_uid(sender, subject, received_at, body)

    return ParsedEmail(
        message_uid=uid,
        sender=sender,
        subject=subject,
        received_at=received_at,
        body=body,
        reply_to=reply_to,
        headers=headers,
        source=source,
    )


def parse_eml_file(path: Path) -> ParsedEmail:
    """Read and parse a `.eml` file."""
    return parse_eml_bytes(path.read_bytes(), source=str(path))


def parse_mbox_file(path: Path) -> list[ParsedEmail]:
    """Read and parse all messages inside an `.mbox` archive."""
    box = mailbox.mbox(str(path))
    parsed: list[ParsedEmail] = []
    try:
        for index, message in enumerate(box):
            raw = message.as_bytes()
            parsed.append(
                parse_eml_bytes(
                    raw,
                    fallback_uid=f"{path.name}#{index}",
                    source=f"{path}#{index}",
                )
            )
    finally:
        box.close()
    return parsed


def _dict_to_parsed_email(item: dict[str, Any], index: int = 0) -> ParsedEmail:
    sender = str(item.get("sender") or item.get("from") or "").strip()
    subject = str(item.get("subject") or "(no subject)").strip() or "(no subject)"
    received_at = _normalize_date(str(item["received_at"]) if item.get("received_at") else None)
    body = str(item.get("body") or item.get("text") or "").strip()
    reply_to = str(item.get("reply_to") or "").strip()

    raw_headers = item.get("headers") or {}
    headers = (
        {str(k).lower(): str(v).strip() for k, v in raw_headers.items()}
        if isinstance(raw_headers, dict)
        else {}
    )
    if reply_to and "reply-to" not in headers:
        headers["reply-to"] = reply_to

    uid = str(
        item.get("message_uid")
        or item.get("message_id")
        or headers.get("message-id")
        or _stable_uid(sender, subject, received_at, f"{index}:{body}")
    ).strip()

    return ParsedEmail(
        message_uid=uid,
        sender=sender,
        subject=subject,
        received_at=received_at,
        body=body,
        reply_to=reply_to or headers.get("reply-to", ""),
        headers=headers,
        source="json",
    )


def parse_json_payload(data: dict[str, Any] | list[dict[str, Any]]) -> list[ParsedEmail]:
    """Parse a JSON email object, list of objects, or `{emails: [...]}` envelope."""
    if isinstance(data, list):
        return [_dict_to_parsed_email(item, idx) for idx, item in enumerate(data)]
    if isinstance(data, dict) and isinstance(data.get("emails"), list):
        return [_dict_to_parsed_email(item, idx) for idx, item in enumerate(data["emails"])]
    if isinstance(data, dict):
        if "raw_eml" in data and isinstance(data["raw_eml"], str):
            return [parse_eml_bytes(data["raw_eml"].encode("utf-8"), source="json:raw_eml")]
        return [_dict_to_parsed_email(data, 0)]
    raise ValueError("Unsupported JSON email payload shape.")


def load_emails_from_path(path: Path) -> list[ParsedEmail]:
    """Load `.eml`, `.mbox`, or `.json` emails from a file or directory."""
    if not path.exists():
        raise FileNotFoundError(f"Path not found: {path}")

    if path.is_file():
        suffix = path.suffix.lower()
        if suffix == ".eml":
            return [parse_eml_file(path)]
        if suffix == ".mbox":
            return parse_mbox_file(path)
        if suffix == ".json":
            loaded = json.loads(path.read_text(encoding="utf-8"))
            return parse_json_payload(loaded)
        raise ValueError(f"Unsupported email file extension: {path.suffix}")

    results: list[ParsedEmail] = []
    files = sorted(
        p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".eml", ".mbox", ".json"}
    )
    for file_path in files:
        results.extend(load_emails_from_path(file_path))
    return results


def _fetch_imap_unread_sync(config: AppConfig, limit: int) -> list[ParsedEmail]:
    if not config.imap_configured:
        raise ValueError("IMAP is not configured. Set IMAP_HOST, IMAP_USER, and IMAP_PASSWORD.")

    client = imaplib.IMAP4_SSL(config.imap_host, config.imap_port)
    try:
        client.login(config.imap_user, config.imap_password)
        status, _ = client.select(config.imap_folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"Failed to select IMAP folder '{config.imap_folder}'.")

        search_status, data = client.uid("SEARCH", None, "UNSEEN")
        if search_status != "OK" or not data or not data[0]:
            return []

        uids = data[0].split()
        selected_uids = uids[-limit:] if limit > 0 else uids
        parsed: list[ParsedEmail] = []
        for uid_bytes in reversed(selected_uids):
            uid_str = uid_bytes.decode("ascii", errors="ignore")
            fetch_status, msg_data = client.uid("FETCH", uid_bytes, "(BODY.PEEK[])")
            if fetch_status != "OK" or not msg_data:
                continue
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                    parsed.append(
                        parse_eml_bytes(
                            part[1],
                            fallback_uid=f"imap:{config.imap_folder}:{uid_str}",
                            source=f"imap:{config.imap_folder}:{uid_str}",
                        )
                    )
                    break
        return parsed
    finally:
        with contextlib.suppress(Exception):
            client.logout()


async def fetch_imap_unread(config: AppConfig, limit: int = 20) -> list[ParsedEmail]:
    """Fetch unread messages from IMAP using `asyncio.to_thread`."""
    return await asyncio.to_thread(_fetch_imap_unread_sync, config, limit)


def _save_imap_draft_sync(
    config: AppConfig,
    to_addr: str,
    subject: str,
    body: str,
    in_reply_to: str = "",
) -> bool:
    if not config.imap_configured or not body.strip():
        return False

    msg = EmailMessage()
    msg["From"] = config.imap_user
    msg["To"] = to_addr
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)

    client = imaplib.IMAP4_SSL(config.imap_host, config.imap_port)
    try:
        client.login(config.imap_user, config.imap_password)
        for folder in ("Drafts", "[Gmail]/Drafts", "INBOX.Drafts"):
            status, _ = client.append(
                folder,
                r"(\Draft)",
                imaplib.Time2Internaldate(datetime.now(UTC).timestamp()),
                msg.as_bytes(),
            )
            if status == "OK":
                return True
        return False
    finally:
        with contextlib.suppress(Exception):
            client.logout()


async def save_imap_draft(
    config: AppConfig,
    to_addr: str,
    subject: str,
    body: str,
    in_reply_to: str = "",
) -> bool:
    """Save a drafted reply into the IMAP Drafts folder via `asyncio.to_thread`."""
    return await asyncio.to_thread(
        _save_imap_draft_sync, config, to_addr, subject, body, in_reply_to
    )


def _matches_pattern(sender_addr: str, sender_domain: str, pattern: str) -> bool:
    pat = pattern.strip().lower()
    if not pat:
        return False
    if pat.startswith("@"):
        return sender_domain == pat[1:]
    if "@" in pat:
        return sender_addr == pat
    return sender_domain == pat or sender_domain.endswith(f".{pat}")


def score_signals(
    email_obj: ParsedEmail,
    config: AppConfig,
    sender_rules: Iterable[SenderRule] = (),
) -> SignalResult:
    """Stage 1 deterministic Signal & Security Scorer."""
    sender_addr = _extract_email_address(email_obj.sender)
    sender_domain = _extract_domain(sender_addr)
    reply_to_addr = _extract_email_address(
        email_obj.reply_to or email_obj.headers.get("reply-to", "")
    )
    reply_to_domain = _extract_domain(reply_to_addr)

    combined_text = f"{email_obj.subject}\n{email_obj.body}".lower()
    reasons: list[str] = []
    matched_keywords: list[str] = []

    is_vip = any(_matches_pattern(sender_addr, sender_domain, pat) for pat in config.vip_senders)
    rule_category: Category | None = None
    rule_boost = 0

    for rule in sender_rules:
        if _matches_pattern(sender_addr, sender_domain, rule.pattern):
            if rule.is_vip:
                is_vip = True
            if rule.category is not None:
                rule_category = rule.category
            rule_boost += rule.priority_boost

    if is_vip:
        reasons.append(f"VIP sender matched ({sender_addr or email_obj.sender})")
    if rule_boost > 0:
        reasons.append(f"Sender rule priority boost (+{rule_boost})")

    has_reply_to_mismatch = bool(
        sender_domain and reply_to_domain and sender_domain != reply_to_domain
    )
    if has_reply_to_mismatch:
        reasons.append(f"Reply-To domain mismatch ({sender_domain} -> {reply_to_domain})")

    list_unsub = email_obj.headers.get("list-unsubscribe", "")
    precedence = email_obj.headers.get("precedence", "").lower()
    has_list_unsubscribe = bool(
        list_unsub or precedence in {"bulk", "list"} or "unsubscribe" in email_obj.body.lower()
    )
    if has_list_unsubscribe:
        reasons.append("Newsletter marker detected (List-Unsubscribe/bulk)")

    urgent_hits = [kw for kw in URGENT_KEYWORDS if kw in combined_text]
    suspicious_hits = [kw for kw in SUSPICIOUS_KEYWORDS if kw in combined_text]
    billing_hits = [kw for kw in BILLING_KEYWORDS if kw in combined_text]
    meeting_hits = [kw for kw in MEETING_KEYWORDS if kw in combined_text]
    action_hits = [kw for kw in ACTION_KEYWORDS if kw in combined_text]

    matched_keywords.extend(urgent_hits)
    matched_keywords.extend(suspicious_hits)
    matched_keywords.extend(billing_hits)
    matched_keywords.extend(meeting_hits)
    matched_keywords.extend(action_hits)

    if urgent_hits:
        reasons.append(f"Urgent keywords: {', '.join(urgent_hits[:4])}")
    if suspicious_hits:
        reasons.append(f"Phishing cues: {', '.join(suspicious_hits[:3])}")
    if billing_hits:
        reasons.append(f"Billing terms: {', '.join(billing_hits[:3])}")
    if meeting_hits:
        reasons.append(f"Meeting terms: {', '.join(meeting_hits[:3])}")
    if action_hits:
        reasons.append(f"Action cues: {', '.join(action_hits[:3])}")

    # Determine suggested category & base priority
    suggested_category: Category = "fyi"
    base_priority = 2
    priority_floor = 1
    priority_ceiling = 5

    if has_reply_to_mismatch or (
        len(suspicious_hits) >= 1 and (has_reply_to_mismatch or not is_vip)
    ):
        if has_reply_to_mismatch or suspicious_hits:
            suggested_category = "suspicious"
            base_priority = 4 if has_reply_to_mismatch else 3
            priority_floor = 3
    elif urgent_hits:
        suggested_category = "urgent"
        base_priority = (
            5 if len(urgent_hits) >= 2 or "p0" in urgent_hits or "outage" in urgent_hits else 4
        )
        priority_floor = 4
    elif has_list_unsubscribe and not is_vip and not action_hits:
        suggested_category = "newsletter"
        base_priority = 1
        priority_ceiling = 2
    elif billing_hits:
        suggested_category = "billing"
        base_priority = 4 if "overdue" in billing_hits else 3
    elif meeting_hits:
        suggested_category = "meeting"
        base_priority = 3
    elif action_hits or "?" in email_obj.body:
        suggested_category = "action_required"
        base_priority = 3
        if "?" in email_obj.body and not action_hits:
            reasons.append("Contains direct question requiring response")

    if rule_category is not None:
        suggested_category = rule_category

    if is_vip and suggested_category != "suspicious":
        base_priority = max(base_priority + 1, 4)
        priority_floor = max(priority_floor, 4)
        if suggested_category == "fyi":
            suggested_category = "action_required"

    if rule_boost:
        base_priority += rule_boost

    base_priority = max(1, min(5, base_priority))
    if not reasons:
        reasons.append("Standard informational message with no escalation triggers")

    return SignalResult(
        suggested_category=suggested_category,
        base_priority=base_priority,
        is_vip=is_vip,
        has_reply_to_mismatch=has_reply_to_mismatch,
        has_list_unsubscribe=has_list_unsubscribe,
        matched_keywords=tuple(dict.fromkeys(matched_keywords)),
        reasons=tuple(dict.fromkeys(reasons)),
        priority_floor=priority_floor,
        priority_ceiling=priority_ceiling,
    )


def _build_heuristic_decision(
    email_obj: ParsedEmail,
    signals: SignalResult,
    config: AppConfig,
) -> TriageDecision:
    sender_name = _extract_sender_name(email_obj.sender)
    category = signals.suggested_category
    priority = signals.base_priority

    first_sentence = _WHITESPACE_RE.sub(" ", email_obj.body).strip()[:180]
    if len(email_obj.body.strip()) > 180:
        first_sentence += "..."

    if category == "urgent":
        summary = (
            f"Urgent message from {sender_name} regarding '{email_obj.subject}'. {first_sentence}"
        ).strip()
        draft_reply = (
            f"Hi {sender_name},\n\n"
            f'Thanks for flagging "{email_obj.subject}". We are investigating this with top '
            "priority right now and will share a status update shortly.\n\nBest regards,"
        )
    elif category == "action_required":
        summary = (
            f"Action requested by {sender_name} on '{email_obj.subject}'. {first_sentence}"
        ).strip()
        draft_reply = (
            f"Hi {sender_name},\n\n"
            f'Thank you for your note regarding "{email_obj.subject}". I am reviewing the '
            "details now and will follow up with confirmation by end of day.\n\nBest regards,"
        )
    elif category == "billing":
        summary = (
            f"Billing/invoice notice from {sender_name} ('{email_obj.subject}'). {first_sentence}"
        ).strip()
        draft_reply = (
            f"Hi {sender_name},\n\n"
            f'Thank you for sending "{email_obj.subject}". We have received the billing '
            "notice and routed it for payment processing and confirmation.\n\nBest regards,"
        )
    elif category == "meeting":
        summary = (
            f"Meeting/scheduling email from {sender_name}: '{email_obj.subject}'. {first_sentence}"
        ).strip()
        draft_reply = (
            f"Hi {sender_name},\n\n"
            f'Thanks for the invite regarding "{email_obj.subject}". I have checked my '
            "calendar and will confirm attendance shortly.\n\nBest regards,"
        )
    elif category == "newsletter":
        summary = f"Newsletter/bulk digest from {sender_name}: '{email_obj.subject}'."
        draft_reply = ""
    elif category == "suspicious":
        summary = (
            f"Potentially suspicious email from {sender_name} ('{email_obj.subject}') "
            "flagged for security review."
        )
        draft_reply = ""
    else:
        summary = f"Informational message from {sender_name}: '{email_obj.subject}'."
        draft_reply = (
            f"Hi {sender_name},\n\n"
            f'Thanks for the update on "{email_obj.subject}". Noted on my end.\n\nBest regards,'
        )

    is_urgent = priority >= config.urgent_threshold or category == "urgent"
    return TriageDecision(
        category=category,
        priority=priority,
        is_urgent=is_urgent,
        summary=summary,
        reasons=signals.reasons,
        draft_reply=draft_reply,
        provider_used="heuristic",
    )


def _build_llm_prompt(email_obj: ParsedEmail, signals: SignalResult) -> str:
    payload = {
        "sender": email_obj.sender,
        "reply_to": email_obj.reply_to,
        "subject": email_obj.subject,
        "received_at": email_obj.received_at,
        "body": email_obj.body[:3000],
        "deterministic_signals": {
            "suggested_category": signals.suggested_category,
            "base_priority": signals.base_priority,
            "is_vip": signals.is_vip,
            "has_reply_to_mismatch": signals.has_reply_to_mismatch,
            "has_list_unsubscribe": signals.has_list_unsubscribe,
            "reasons": list(signals.reasons),
        },
    }
    return (
        "You are an expert email triage assistant. Analyze the email and deterministic signals, "
        "then respond ONLY with a JSON object containing keys:\n"
        '- "category": one of '
        '["urgent","action_required","billing","meeting","newsletter","fyi","suspicious"]\n'
        '- "priority": integer 1 (lowest) to 5 (highest)\n'
        '- "summary": concise 1-2 sentence summary\n'
        '- "reasons": array of short strings explaining classification\n'
        '- "draft_reply": concise polite reply, or "" for newsletter or suspicious mail\n\n'
        f"Email Input:\n{json.dumps(payload, indent=2)}"
    )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("LLM response did not contain a valid JSON object.")


async def _call_ollama(
    client: httpx.AsyncClient,
    config: AppConfig,
    prompt: str,
) -> dict[str, Any]:
    resp = await client.post(
        f"{config.ollama_base_url}/api/chat",
        json={
            "model": config.ollama_model,
            "stream": False,
            "format": "json",
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    content = ""
    if isinstance(data.get("message"), dict):
        content = str(data["message"].get("content", ""))
    elif "response" in data:
        content = str(data["response"])
    return _extract_json_object(content)


async def _call_gemini(
    client: httpx.AsyncClient,
    config: AppConfig,
    prompt: str,
) -> dict[str, Any]:
    if not config.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is not configured.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{config.gemini_model}:generateContent"
    )
    resp = await client.post(
        url,
        params={"key": config.gemini_api_key},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json_object(str(text))


async def _call_openai(
    client: httpx.AsyncClient,
    config: AppConfig,
    prompt: str,
) -> dict[str, Any]:
    if not config.openai_api_key:
        raise ValueError("OPENAI_API_KEY is not configured.")
    resp = await client.post(
        f"{config.openai_base_url}/chat/completions",
        headers={"Authorization": f"Bearer {config.openai_api_key}"},
        json={
            "model": config.openai_model,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    text = data["choices"][0]["message"]["content"]
    return _extract_json_object(str(text))


def _merge_llm_with_guardrails(
    raw: dict[str, Any],
    signals: SignalResult,
    config: AppConfig,
    provider_name: ResolvedLLMProvider,
) -> TriageDecision:
    raw_cat = str(raw.get("category", signals.suggested_category)).strip().lower()
    category: Category = (
        raw_cat if raw_cat in VALID_CATEGORIES else signals.suggested_category  # type: ignore[assignment]
    )
    # Security guardrail: never downgrade Reply-To spoofing to newsletter/fyi
    if signals.has_reply_to_mismatch and category in {"newsletter", "fyi"}:
        category = "suspicious"

    try:
        llm_priority = int(raw.get("priority", signals.base_priority))
    except (TypeError, ValueError):
        llm_priority = signals.base_priority

    priority = max(1, min(5, llm_priority))
    priority = max(signals.priority_floor, priority)
    if category == "newsletter":
        priority = min(signals.priority_ceiling, priority)

    summary = str(raw.get("summary") or "").strip() or (
        f"Triaged {category} email (priority {priority}/5)."
    )

    llm_reasons = raw.get("reasons")
    combined_reasons = list(signals.reasons)
    if isinstance(llm_reasons, list):
        for item in llm_reasons:
            text = str(item).strip()
            if text and text not in combined_reasons:
                combined_reasons.append(text)

    if category in {"newsletter", "suspicious"}:
        draft_reply = ""
    else:
        draft_reply = str(raw.get("draft_reply") or "").strip()

    is_urgent = priority >= config.urgent_threshold or category == "urgent"
    return TriageDecision(
        category=category,
        priority=priority,
        is_urgent=is_urgent,
        summary=summary,
        reasons=tuple(combined_reasons),
        draft_reply=draft_reply,
        provider_used=provider_name,
    )


async def classify_and_draft(
    email_obj: ParsedEmail,
    config: AppConfig,
    *,
    sender_rules: Iterable[SenderRule] = (),
    client: httpx.AsyncClient | None = None,
    provider_override: ResolvedLLMProvider | None = None,
) -> TriageDecision:
    """Run two-stage email triage: deterministic signal scorer + LLM/heuristic drafter."""
    signals = score_signals(email_obj, config, sender_rules)
    provider: ResolvedLLMProvider = provider_override or config.resolve_provider()

    if provider == "heuristic":
        return _build_heuristic_decision(email_obj, signals, config)

    prompt = _build_llm_prompt(email_obj, signals)
    owns_client = client is None
    active_client = client or httpx.AsyncClient()
    try:
        if provider == "ollama":
            raw = await _call_ollama(active_client, config, prompt)
        elif provider == "gemini":
            raw = await _call_gemini(active_client, config, prompt)
        elif provider == "openai":
            raw = await _call_openai(active_client, config, prompt)
        else:
            return _build_heuristic_decision(email_obj, signals, config)

        decision = _merge_llm_with_guardrails(raw, signals, config, provider)
        if not decision.draft_reply and decision.category not in {"newsletter", "suspicious"}:
            fallback = _build_heuristic_decision(email_obj, signals, config)
            return TriageDecision(
                category=decision.category,
                priority=decision.priority,
                is_urgent=decision.is_urgent,
                summary=decision.summary,
                reasons=decision.reasons,
                draft_reply=fallback.draft_reply,
                provider_used=decision.provider_used,
            )
        return decision
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        # Graceful fallback when configured LLM endpoint is unreachable or returns malformed output
        return _build_heuristic_decision(email_obj, signals, config)
    finally:
        if owns_client:
            await active_client.aclose()
