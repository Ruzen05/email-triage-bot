# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-05

### Added
- Typed `AppConfig` loader supporting `.env` configuration for SQLite, IMAP, VIP senders, LLM providers, Discord/Telegram alerts, and FastAPI web server settings.
- Async SQLite database layer (`WAL` mode, foreign keys enabled, serialized write lock, `schema_migrations`) with `triaged_emails` and `sender_rules` tables.
- Multi-format email ingestion (`.eml`, `.mbox`, JSON payloads, and async IMAP unread fetcher + Drafts appender).
- Two-stage triage engine: deterministic Signal & Security Scorer (`Reply-To` spoofing detection, `List-Unsubscribe`, VIP boosts, urgent/billing/meeting/action signals) plus LLM Triage & Reply Drafter supporting Ollama, Gemini, OpenAI-compatible APIs, and deterministic heuristic fallback with newsletter/suspicious no-reply guardrails.
- Urgent alert dispatchers for Discord webhooks and Telegram Bot API via `httpx.AsyncClient`.
- Typer + Rich CLI (`run`, `fetch-imap`, `list`, `show`, `approve`, `vip add`, `vip list`, `serve`).
- Dark-mode FastAPI Email Triage Inbox UI (`GET /`, `GET /api/emails`, `POST /api/triage`, `POST /api/emails/{id}/status`, `GET /api/stats`, `GET /health`).
- Realistic `.eml` sample inbox (`samples/`) and automated pytest suite.
