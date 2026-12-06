# Contributing to Email Triage Bot

Thank you for contributing to `email-triage-bot`!

## Development Setup

```bash
uv sync --python 3.12
cp .env.example .env
```

## Code Quality Checks

Run formatting, linting, and the full test suite before opening a pull request:

```bash
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

## Guidelines

- Keep `ruff` rules passing with zero warnings (`line-length = 100`, Python 3.11+ typing syntax).
- Add unit tests for any new parser, signal rule, LLM provider adapter, alert target, or API endpoint.
- Avoid real network calls in tests; use `httpx.MockTransport` and FastAPI `TestClient`.
- Update `CHANGELOG.md` under `[Unreleased]` for user-visible changes.
