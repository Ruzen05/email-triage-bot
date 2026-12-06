# Email Triage Bot

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Typer CLI](https://img.shields.io/badge/Typer-CLI-0ea5e9)](https://typer.tiangolo.com/)
[![Ruff](https://img.shields.io/badge/lint-ruff-d7ff64)](https://docs.astral.sh/ruff/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A production-ready, two-stage AI and deterministic email triage engine with SQLite (`WAL`) persistence, security signal scoring, tailored draft reply generation, Discord/Telegram urgent alerts, a Rich Typer CLI, and a dark-mode FastAPI Inbox UI.

## Architecture

```mermaid
flowchart LR
    Mail["Mail Sources\n(.eml / .mbox / JSON / IMAP)"] --> Scorer["Stage 1: Deterministic\nSignal & Security Scorer\n(VIP, Keywords, Reply-To Spoof,\nList-Unsubscribe, Billing)"]
    Scorer --> Drafter["Stage 2: LLM Triage & Reply Drafter\n(Ollama / Gemini / OpenAI / Heuristic)\n+ Newsletter/Suspicious No-Reply Guardrail"]
    Drafter --> DB[("SQLite WAL Store\ntriaged_emails & sender_rules")]
    DB --> Alerts["Urgent Alert Dispatcher\n(Discord Webhook & Telegram Bot)"]
    DB --> Inbox["Dark-Mode Inbox UI & CLI\n(FastAPI + Typer/Rich)"]
```

### Two-Stage Triage Design

1. **Deterministic Signal & Security Scorer (`score_signals`)**:
   - **VIP & Rule Matching**: Matches `VIP_SENDERS` from `.env` and `sender_rules` from SQLite (`email@domain.com` or `@domain.com`) to enforce priority floors and boosts.
   - **Phishing & Spoofing Detection**: Flags `Reply-To` domain mismatches against the `From` domain and credential-harvesting language as `suspicious`.
   - **Newsletter Detection**: Inspects `List-Unsubscribe`, `Precedence: bulk|list`, and unsubscribe markers.
   - **Keyword Signals**: Scores urgent incident terms (`outage`, `P0`, `incident`, `overdue`, `security alert`, `expiring today`, `deadline`), billing/invoice terms, meeting invites, and action requests.
2. **LLM Triage & Reply Drafter (`classify_and_draft`)**:
   - Supports **Ollama**, **Gemini**, **OpenAI-compatible** APIs, or deterministic **heuristic** mode (`LLM_PROVIDER=auto|ollama|gemini|openai|heuristic`) with automatic fallback if an LLM endpoint is unavailable.
   - Enforces safety guardrails: suspicious/newsletter messages never receive a suggested reply (`draft_reply == ""`), and `Reply-To` spoofing cannot be downgraded to `fyi` or `newsletter`.

## Quickstart & Sample Triage Walkthrough

```bash
# 1. Install dependencies with uv
uv sync --python 3.12

# 2. Copy sample configuration (optional; works out of the box in heuristic/auto mode)
cp .env.example .env

# 3. Triage the bundled realistic sample emails immediately
uv run email-triage run samples/
```

Expected triage results for `samples/`:
- `01_prod_outage_urgent.eml` -> `urgent` (P5, urgent alert triggered, draft reply generated)
- `02_client_proposal_action.eml` -> `action_required` (P3–P4, tailored SOW review draft reply)
- `03_billing_invoice.eml` -> `billing` (P3, invoice acknowledgment draft reply)
- `04_marketing_newsletter.eml` -> `newsletter` (P1, `List-Unsubscribe` detected, empty draft reply)
- `05_suspicious_phishing.eml` -> `suspicious` (P4, `Reply-To` domain mismatch detected, empty draft reply)

Inspect and manage triaged mail from the terminal:

```bash
# List urgent items only
uv run email-triage list --urgent-only

# View full signal breakdown and draft reply for record #1
uv run email-triage show 1

# Register a VIP client domain with +1 priority boost
uv run email-triage vip add @northstar-partners.com --boost 1

# Approve a triaged email and mark it replied
uv run email-triage approve 1 --status replied
```

## CLI Reference

You can invoke the CLI via `email-triage` or `python -m email_triage`:

| Command | Description |
| --- | --- |
| `email-triage run <file_or_dir>` | Triage `.eml`, `.mbox`, or `.json` file(s) with UID deduplication (`--provider`, `--no-alerts`, `--json`). |
| `email-triage fetch-imap` | Fetch unread IMAP messages (`--limit 20`, `--save-imap-drafts`, `--no-alerts`). |
| `email-triage list` | List triaged emails (`--urgent-only`, `--category`, `--status`, `--limit`). |
| `email-triage show <id>` | Display metadata, summary, signal reasons, and draft reply in a Rich panel. |
| `email-triage approve <id>` | Update status (`--status replied\|reviewed\|archived`) and optional `--reply`. |
| `email-triage vip add <pattern>` | Persist a VIP email/domain rule (`--boost`, `--category`). |
| `email-triage vip list` | Display `.env` VIPs and SQLite `sender_rules`. |
| `email-triage serve` | Launch the FastAPI dark-mode Inbox UI (`--host`, `--port`). |

## Dark-Mode Web Inbox & API

Start the web server:

```bash
uv run email-triage serve
# Open http://127.0.0.1:8080
```

Available HTTP endpoints:
- `GET /` — Dark-mode Email Triage Inbox UI with priority badges, category filters, urgent highlights, live `+ Triage Email` modal, and editable draft reply pane.
- `GET /api/emails` — Query triaged emails (`?urgent_only=true&category=...&status=...&limit=100`).
- `POST /api/triage` — Triage a JSON email payload or `raw_eml` string and persist it.
- `POST /api/emails/{id}/status` — Update `status` (`pending|reviewed|archived|replied`) and optional `draft_reply`.
- `GET /api/stats` — Aggregate counts by category, status, and urgency.
- `GET /health` — Service health and active provider check.

## Docker Compose

```bash
cp .env.example .env
docker compose up --build -d
```

SQLite data is persisted to `./data/email_triage.db` and the Inbox UI is exposed on `http://localhost:8080`.

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_PATH` | `data/email_triage.db` | SQLite file path (`WAL` mode enabled automatically). |
| `IMAP_HOST` / `IMAP_PORT` | `""` / `993` | IMAP server hostname and SSL port. |
| `IMAP_USER` / `IMAP_PASSWORD` | `""` | IMAP credentials for `fetch-imap`. |
| `IMAP_FOLDER` | `INBOX` | Target IMAP mailbox folder. |
| `VIP_SENDERS` | `""` | Comma-separated VIP emails or `@domain` patterns. |
| `LLM_PROVIDER` | `auto` | `auto`, `ollama`, `gemini`, `openai`, or `heuristic`. |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `llama3.2` | Local Ollama endpoint and model. |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | `""` / `gemini-2.0-flash` | Google Gemini API key and model. |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` | `https://api.openai.com/v1` / `""` / `gpt-4o-mini` | OpenAI-compatible endpoint, API key, and model. |
| `URGENT_THRESHOLD` | `4` | Priority threshold (`1`–`5`) for triggering urgent alerts. |
| `DISCORD_WEBHOOK_URL` | `""` | Discord webhook URL for urgent alerts. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | `""` | Telegram Bot API credentials for urgent alerts. |
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `8080` | FastAPI server bind host and port. |

## Testing & Verification

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest -v
```
