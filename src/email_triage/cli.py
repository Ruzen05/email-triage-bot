"""Typer + Rich command-line interface for Email Triage Bot."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from email_triage import __version__
from email_triage.config import AppConfig, ResolvedLLMProvider, load_config
from email_triage.db import Database
from email_triage.models import VALID_CATEGORIES, VALID_STATUSES, Category
from email_triage.services.classifier import (
    fetch_imap_unread,
    load_emails_from_path,
    save_imap_draft,
)
from email_triage.services.pipeline import triage_emails
from email_triage.web import create_app

app = typer.Typer(
    name="email-triage",
    help="Two-stage AI & deterministic email triage bot with CLI and dark-mode web inbox.",
    no_args_is_help=True,
)
vip_app = typer.Typer(help="Manage VIP senders and domain rules.")
app.add_typer(vip_app, name="vip")

console = Console()

CATEGORY_COLORS: dict[str, str] = {
    "urgent": "bold red",
    "suspicious": "bold magenta",
    "action_required": "bold yellow",
    "billing": "cyan",
    "meeting": "blue",
    "fyi": "green",
    "newsletter": "dim white",
}


def _priority_badge(priority: int) -> str:
    if priority >= 5:
        return "[bold red]P5[/bold red]"
    if priority == 4:
        return "[bold yellow]P4[/bold yellow]"
    if priority == 3:
        return "[cyan]P3[/cyan]"
    if priority == 2:
        return "[green]P2[/green]"
    return "[dim]P1[/dim]"


async def _open_db(config: AppConfig) -> Database:
    db = Database(config.database_path)
    await db.initialize()
    return db


def _render_triage_table(records_info: list[tuple[int, str, int, str, str, bool, bool]]) -> None:
    table = Table(title="Triage Results", box=box.ROUNDED, show_lines=False)
    table.add_column("ID", style="bold", width=5)
    table.add_column("Pri", width=5)
    table.add_column("Category", width=16)
    table.add_column("Sender", max_width=28)
    table.add_column("Subject", max_width=40)
    table.add_column("State", width=12)

    for email_id, category, priority, sender, subject, created, alert_sent in records_info:
        color = CATEGORY_COLORS.get(category, "white")
        state = "NEW" if created else "DUPLICATE"
        if alert_sent:
            state += " + ALERT"
        table.add_row(
            str(email_id),
            _priority_badge(priority),
            f"[{color}]{category}[/{color}]",
            sender,
            subject,
            state,
        )
    console.print(table)


@app.callback(invoke_without_command=True)
def main_callback(
    version: Annotated[
        bool,
        typer.Option("--version", "-V", help="Show version and exit.", is_eager=True),
    ] = False,
) -> None:
    """Email Triage Bot CLI."""
    if version:
        console.print(f"email-triage v{__version__}")
        raise typer.Exit()


@app.command("run")
def run_triage(
    target: Annotated[Path, typer.Argument(help="Path to an .eml, .mbox, .json file or folder.")],
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="Override LLM provider: ollama|gemini|openai|heuristic."),
    ] = None,
    no_alerts: Annotated[
        bool,
        typer.Option("--no-alerts", help="Disable Discord/Telegram urgent alerts for this run."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print structured JSON output."),
    ] = False,
) -> None:
    """Triage one email file or all supported email files inside a directory."""
    if not target.exists():
        console.print(f"[red]Path not found:[/red] {target}")
        raise typer.Exit(code=1)

    provider_override: ResolvedLLMProvider | None = None
    if provider is not None:
        normalized = provider.strip().lower()
        if normalized not in ("ollama", "gemini", "openai", "heuristic"):
            console.print(f"[red]Invalid provider:[/red] {provider}")
            raise typer.Exit(code=2)
        provider_override = normalized  # type: ignore[assignment]

    config = load_config()
    emails = load_emails_from_path(target)
    if not emails:
        console.print(f"[yellow]No supported email files found in {target}.[/yellow]")
        raise typer.Exit()

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            summary = await triage_emails(
                emails,
                db,
                config,
                send_alerts=not no_alerts,
                provider_override=provider_override,
            )
        finally:
            await db.close()

        if json_output:
            payload = {
                "processed": summary.processed,
                "created_count": summary.created_count,
                "skipped_duplicates": summary.skipped_duplicates,
                "urgent_alerts_sent": summary.urgent_alerts_sent,
                "items": [
                    {
                        "created": item.created,
                        "alert_sent": item.alert_sent,
                        "provider_used": item.provider_used,
                        **item.record.to_dict(),
                    }
                    for item in summary.items
                ],
            }
            console.print_json(json.dumps(payload))
            return

        rows = [
            (
                item.record.id,
                item.record.category,
                item.record.priority,
                item.record.sender,
                item.record.subject,
                item.created,
                item.alert_sent,
            )
            for item in summary.items
        ]
        _render_triage_table(rows)
        console.print(
            f"[bold]Processed:[/bold] {summary.processed} | "
            f"[green]New:[/green] {summary.created_count} | "
            f"[yellow]Duplicates:[/yellow] {summary.skipped_duplicates} | "
            f"[red]Urgent alerts sent:[/red] {summary.urgent_alerts_sent}"
        )

    asyncio.run(_execute())


@app.command("fetch-imap")
def fetch_imap_command(
    limit: Annotated[int, typer.Option("--limit", help="Maximum unread messages to fetch.")] = 20,
    save_imap_drafts: Annotated[
        bool,
        typer.Option("--save-imap-drafts", help="Append generated draft replies to IMAP Drafts."),
    ] = False,
    no_alerts: Annotated[
        bool,
        typer.Option("--no-alerts", help="Disable urgent webhook alerts."),
    ] = False,
) -> None:
    """Fetch unread messages from IMAP, triage them, and optionally save IMAP drafts."""
    config = load_config()
    if not config.imap_configured:
        console.print(
            "[red]IMAP is not configured.[/red] "
            "Set IMAP_HOST, IMAP_USER, and IMAP_PASSWORD in .env."
        )
        raise typer.Exit(code=1)

    async def _execute() -> None:
        emails = await fetch_imap_unread(config, limit=limit)
        if not emails:
            console.print("[green]No unread messages found in IMAP folder.[/green]")
            return

        db = await _open_db(config)
        try:
            summary = await triage_emails(emails, db, config, send_alerts=not no_alerts)
        finally:
            await db.close()

        drafts_saved = 0
        if save_imap_drafts:
            for item in summary.items:
                if item.created and item.record.draft_reply.strip():
                    saved = await save_imap_draft(
                        config,
                        to_addr=item.record.sender,
                        subject=item.record.subject,
                        body=item.record.draft_reply,
                        in_reply_to=item.record.message_uid,
                    )
                    if saved:
                        drafts_saved += 1

        rows = [
            (
                item.record.id,
                item.record.category,
                item.record.priority,
                item.record.sender,
                item.record.subject,
                item.created,
                item.alert_sent,
            )
            for item in summary.items
        ]
        _render_triage_table(rows)
        console.print(
            f"[bold]Fetched:[/bold] {summary.processed} | "
            f"[green]New:[/green] {summary.created_count} | "
            f"[cyan]IMAP drafts saved:[/cyan] {drafts_saved}"
        )

    asyncio.run(_execute())


@app.command("list")
def list_emails_command(
    urgent_only: Annotated[
        bool,
        typer.Option("--urgent-only", help="Only show urgent messages."),
    ] = False,
    category: Annotated[
        str | None,
        typer.Option("--category", help="Filter by category."),
    ] = None,
    status: Annotated[
        str | None,
        typer.Option("--status", help="Filter by status (pending|reviewed|archived|replied)."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Maximum rows to display.")] = 50,
) -> None:
    """List triaged emails stored in SQLite."""
    if category is not None and category not in VALID_CATEGORIES:
        console.print(f"[red]Invalid category:[/red] {category}")
        raise typer.Exit(code=2)
    if status is not None and status not in VALID_STATUSES:
        console.print(f"[red]Invalid status:[/red] {status}")
        raise typer.Exit(code=2)

    config = load_config()

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            records = await db.list_emails(
                urgent_only=urgent_only,
                category=category,
                status=status,
                limit=limit,
            )
        finally:
            await db.close()

        if not records:
            console.print("[yellow]No triaged emails match the filter.[/yellow]")
            return

        table = Table(title="Triaged Inbox", box=box.ROUNDED)
        table.add_column("ID", style="bold", width=5)
        table.add_column("Pri", width=5)
        table.add_column("Category", width=16)
        table.add_column("Status", width=10)
        table.add_column("Sender", max_width=28)
        table.add_column("Subject", max_width=42)

        for rec in records:
            color = CATEGORY_COLORS.get(rec.category, "white")
            urgent_mark = " [red]![/red]" if rec.is_urgent else ""
            table.add_row(
                str(rec.id),
                _priority_badge(rec.priority),
                f"[{color}]{rec.category}[/{color}]{urgent_mark}",
                rec.status,
                rec.sender,
                rec.subject,
            )
        console.print(table)

    asyncio.run(_execute())


@app.command("show")
def show_email_command(
    email_id: Annotated[int, typer.Argument(help="Triaged email ID.")],
) -> None:
    """Show full triage details, reasoning signals, and draft reply for an email."""
    config = load_config()

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            rec = await db.get_email(email_id)
        finally:
            await db.close()

        if rec is None:
            console.print(f"[red]Email #{email_id} not found.[/red]")
            raise typer.Exit(code=1)

        reasons_block = "\n".join(f"• {r}" for r in rec.reasons) or "• None"
        draft_block = rec.draft_reply if rec.draft_reply else "(No reply recommended)"
        body = (
            f"[bold]From:[/bold] {rec.sender}\n"
            f"[bold]Subject:[/bold] {rec.subject}\n"
            f"[bold]Received:[/bold] {rec.received_at}\n"
            f"[bold]Category:[/bold] {rec.category} | [bold]Priority:[/bold] {rec.priority}/5 | "
            f"[bold]Urgent:[/bold] {'Yes' if rec.is_urgent else 'No'} | "
            f"[bold]Status:[/bold] {rec.status}\n\n"
            f"[bold]Summary:[/bold]\n{rec.summary}\n\n"
            f"[bold]Signals & Reasons:[/bold]\n{reasons_block}\n\n"
            f"[bold]Draft Reply:[/bold]\n{draft_block}"
        )
        console.print(
            Panel(body, title=f"Email #{rec.id} ({rec.message_uid})", border_style="cyan")
        )

    asyncio.run(_execute())


@app.command("approve")
def approve_email_command(
    email_id: Annotated[int, typer.Argument(help="Triaged email ID to approve.")],
    status: Annotated[
        str,
        typer.Option("--status", help="Target status: replied|reviewed|archived."),
    ] = "replied",
    reply: Annotated[
        str | None,
        typer.Option("--reply", help="Optional updated draft reply text."),
    ] = None,
) -> None:
    """Approve a triaged email (mark as replied/reviewed/archived)."""
    if status not in VALID_STATUSES:
        console.print(f"[red]Invalid status:[/red] {status}")
        raise typer.Exit(code=2)

    config = load_config()

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            updated = await db.update_status(
                email_id,
                status,  # type: ignore[arg-type]
                draft_reply=reply,
            )
        finally:
            await db.close()

        if updated is None:
            console.print(f"[red]Email #{email_id} not found.[/red]")
            raise typer.Exit(code=1)

        console.print(
            f"[green]Updated Email #{updated.id}[/green] -> status=[bold]{updated.status}[/bold]"
        )

    asyncio.run(_execute())


@vip_app.command("add")
def vip_add_command(
    email_or_domain: Annotated[
        str,
        typer.Argument(help="Email address (ceo@acme.com) or domain (@acme.com / acme.com)."),
    ],
    boost: Annotated[
        int,
        typer.Option("--boost", help="Additional priority boost (0-3)."),
    ] = 1,
    category: Annotated[
        str | None,
        typer.Option("--category", help="Optional default category override."),
    ] = None,
) -> None:
    """Register a VIP sender or domain rule in SQLite."""
    if category is not None and category not in VALID_CATEGORIES:
        console.print(f"[red]Invalid category:[/red] {category}")
        raise typer.Exit(code=2)

    config = load_config()
    cat_typed: Category | None = category  # type: ignore[assignment]

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            rule = await db.add_sender_rule(
                email_or_domain,
                category=cat_typed,
                priority_boost=boost,
                is_vip=True,
            )
        finally:
            await db.close()

        console.print(
            f"[green]Saved VIP rule:[/green] pattern={rule.pattern}, "
            f"boost=+{rule.priority_boost}, category={rule.category or 'auto'}"
        )

    asyncio.run(_execute())


@vip_app.command("list")
def vip_list_command() -> None:
    """List saved sender rules and configured VIP senders."""
    config = load_config()

    async def _execute() -> None:
        db = await _open_db(config)
        try:
            rules = await db.list_sender_rules()
        finally:
            await db.close()

        table = Table(title="Sender & VIP Rules", box=box.ROUNDED)
        table.add_column("Source", width=10)
        table.add_column("Pattern", width=30)
        table.add_column("VIP", width=6)
        table.add_column("Boost", width=7)
        table.add_column("Category", width=16)

        for pat in config.vip_senders:
            table.add_row(".env", pat, "Yes", "+1", "auto")
        for rule in rules:
            table.add_row(
                "sqlite",
                rule.pattern,
                "Yes" if rule.is_vip else "No",
                f"+{rule.priority_boost}",
                rule.category or "auto",
            )
        console.print(table)

    asyncio.run(_execute())


@app.command("serve")
def serve_command(
    host: Annotated[str | None, typer.Option("--host", help="Bind host override.")] = None,
    port: Annotated[int | None, typer.Option("--port", help="Bind port override.")] = None,
) -> None:
    """Start the FastAPI dark-mode Email Triage Inbox server."""
    config = load_config()
    bind_host = host or config.web_host
    bind_port = port or config.web_port
    console.print(f"[cyan]Starting Email Triage Inbox at http://{bind_host}:{bind_port}[/cyan]")
    fastapi_app = create_app(config=config)
    uvicorn.run(fastapi_app, host=bind_host, port=bind_port)
