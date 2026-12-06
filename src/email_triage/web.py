"""FastAPI application and dark-mode Email Triage Inbox UI."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from email_triage import __version__
from email_triage.config import AppConfig, load_config
from email_triage.db import Database
from email_triage.models import VALID_CATEGORIES, VALID_STATUSES, EmailStatus
from email_triage.services.classifier import parse_json_payload
from email_triage.services.pipeline import triage_emails


class TriageRequest(BaseModel):
    """Payload accepted by `POST /api/triage`."""

    message_uid: str | None = None
    sender: str | None = None
    subject: str | None = None
    body: str | None = None
    received_at: str | None = None
    reply_to: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    raw_eml: str | None = None
    send_alerts: bool = True


class StatusUpdateRequest(BaseModel):
    """Payload accepted by `POST /api/emails/{id}/status`."""

    status: EmailStatus
    draft_reply: str | None = None


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Email Triage Inbox</title>
  <style>
    :root {
      --bg: #0b101b;
      --panel: #111827;
      --panel-alt: #182234;
      --border: #243047;
      --text: #e5e7eb;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --urgent: #ef4444;
      --warn: #f59e0b;
      --ok: #22c55e;
      --purple: #a855f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 16px 24px;
      border-bottom: 1px solid var(--border);
      background: var(--panel);
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .brand h1 { margin: 0; font-size: 1.15rem; font-weight: 700; letter-spacing: -0.01em; }
    .pill {
      font-size: 0.75rem;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(56, 189, 248, 0.15);
      color: var(--accent);
      border: 1px solid rgba(56, 189, 248, 0.3);
    }
    .stats-bar {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
      gap: 12px;
      padding: 16px 24px;
      border-bottom: 1px solid var(--border);
      background: #0e1524;
    }
    .stat-card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
    }
    .stat-label { font-size: 0.75rem; color: var(--muted); text-transform: uppercase; }
    .stat-value { font-size: 1.45rem; font-weight: 700; margin-top: 4px; }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding: 14px 24px;
      border-bottom: 1px solid var(--border);
      align-items: center;
    }
    .btn {
      background: var(--panel-alt);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 7px 12px;
      font-size: 0.85rem;
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .btn:hover { border-color: var(--accent); }
    .btn.active {
      background: rgba(56, 189, 248, 0.18);
      border-color: var(--accent);
      color: var(--accent);
    }
    .btn.primary {
      background: var(--accent);
      color: #06101d;
      border-color: var(--accent);
      font-weight: 600;
    }
    .btn.danger {
      background: rgba(239, 68, 68, 0.15);
      border-color: var(--urgent);
      color: #fca5a5;
    }
    .btn.success {
      background: rgba(34, 197, 94, 0.16);
      border-color: var(--ok);
      color: #86efac;
    }
    main {
      display: grid;
      grid-template-columns: 1.1fr 1.2fr;
      flex: 1;
      min-height: 0;
    }
    @media (max-width: 900px) {
      main { grid-template-columns: 1fr; }
    }
    .inbox-list {
      border-right: 1px solid var(--border);
      overflow-y: auto;
      max-height: calc(100vh - 210px);
    }
    .email-row {
      padding: 14px 20px;
      border-bottom: 1px solid var(--border);
      cursor: pointer;
      transition: background 0.12s ease;
      border-left: 3px solid transparent;
    }
    .email-row:hover { background: var(--panel-alt); }
    .email-row.selected { background: #1a263a; border-left-color: var(--accent); }
    .email-row.urgent { border-left-color: var(--urgent); background: rgba(239, 68, 68, 0.06); }
    .row-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 6px;
    }
    .badges { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
    .badge {
      font-size: 0.7rem;
      font-weight: 600;
      padding: 2px 8px;
      border-radius: 6px;
      text-transform: uppercase;
    }
    .pri-5, .pri-4 {
      background: rgba(239, 68, 68, 0.2);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.45);
    }
    .pri-3 {
      background: rgba(56, 189, 248, 0.18);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.4);
    }
    .pri-2, .pri-1 {
      background: rgba(148, 163, 184, 0.15);
      color: var(--muted);
      border: 1px solid var(--border);
    }
    .cat-urgent { background: rgba(239, 68, 68, 0.18); color: #fca5a5; }
    .cat-suspicious { background: rgba(168, 85, 247, 0.22); color: #d8b4fe; }
    .cat-action_required { background: rgba(245, 158, 11, 0.18); color: #fcd34d; }
    .cat-billing { background: rgba(56, 189, 248, 0.18); color: #7dd3fc; }
    .cat-meeting { background: rgba(59, 130, 246, 0.18); color: #93c5fd; }
    .cat-fyi { background: rgba(34, 197, 94, 0.15); color: #86efac; }
    .cat-newsletter { background: rgba(100, 116, 139, 0.2); color: #cbd5e1; }
    .subject { font-weight: 600; font-size: 0.95rem; margin-bottom: 4px; }
    .meta { font-size: 0.8rem; color: var(--muted); }
    .detail-pane {
      padding: 22px 24px;
      overflow-y: auto;
      max-height: calc(100vh - 210px);
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 16px;
    }
    .reasons-list { margin: 8px 0 0; padding-left: 18px; color: var(--muted); font-size: 0.88rem; }
    textarea, input {
      width: 100%;
      background: #0b1220;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
      font-family: inherit;
      font-size: 0.9rem;
    }
    textarea { min-height: 140px; resize: vertical; line-height: 1.5; }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(3, 7, 18, 0.78);
      display: none; align-items: center; justify-content: center; padding: 20px;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      width: 100%; max-width: 560px; background: var(--panel); border: 1px solid var(--border);
      border-radius: 12px; padding: 20px;
    }
    .field { margin-bottom: 12px; }
    .field label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 4px; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>Email Triage Inbox</h1>
      <span class="pill">Two-Stage Signal + AI Triage</span>
    </div>
    <div style="display:flex; gap:8px;">
      <button class="btn" onclick="refreshAll()">Refresh</button>
      <button class="btn primary" onclick="openTriageModal()">+ Triage Email</button>
    </div>
  </header>

  <section class="stats-bar" id="statsBar">
    <div class="stat-card">
      <div class="stat-label">Total</div>
      <div class="stat-value" id="statTotal">0</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Urgent</div>
      <div class="stat-value" id="statUrgent" style="color:var(--urgent)">0</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Pending</div>
      <div class="stat-value" id="statPending" style="color:var(--warn)">0</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Replied</div>
      <div class="stat-value" id="statReplied" style="color:var(--ok)">0</div>
    </div>
  </section>

  <section class="toolbar">
    <button class="btn active" data-cat="" onclick="setCategory('', this)">All</button>
    <button class="btn" data-cat="urgent" onclick="setCategory('urgent', this)">Urgent</button>
    <button
      class="btn"
      data-cat="action_required"
      onclick="setCategory('action_required', this)"
    >Action Required</button>
    <button class="btn" data-cat="billing" onclick="setCategory('billing', this)">Billing</button>
    <button class="btn" data-cat="meeting" onclick="setCategory('meeting', this)">Meeting</button>
    <button
      class="btn"
      data-cat="suspicious"
      onclick="setCategory('suspicious', this)"
    >Suspicious</button>
    <button
      class="btn"
      data-cat="newsletter"
      onclick="setCategory('newsletter', this)"
    >Newsletter</button>
    <button class="btn" data-cat="fyi" onclick="setCategory('fyi', this)">FYI</button>
    <button class="btn danger" id="urgentToggle" onclick="toggleUrgentOnly()">Urgent Only</button>
  </section>

  <main>
    <div class="inbox-list" id="inboxList"></div>
    <div class="detail-pane" id="detailPane">
      <div class="card">
        <p class="meta">Select a triaged email to inspect signals and edit its draft reply.</p>
      </div>
    </div>
  </main>

  <div class="modal-backdrop" id="triageModal">
    <div class="modal">
      <h3 style="margin-top:0">Triage Incoming Email</h3>
      <div class="field">
        <label>Sender</label>
        <input id="inSender" placeholder="oncall@company.com" />
      </div>
      <div class="field">
        <label>Reply-To (optional)</label>
        <input id="inReplyTo" placeholder="optional@domain.com" />
      </div>
      <div class="field">
        <label>Subject</label>
        <input id="inSubject" placeholder="P0: Production API outage" />
      </div>
      <div class="field">
        <label>Body</label>
        <textarea id="inBody" placeholder="Paste email body..."></textarea>
      </div>
      <div class="actions">
        <button class="btn primary" onclick="submitTriage()">Run Triage</button>
        <button class="btn" onclick="closeTriageModal()">Cancel</button>
      </div>
    </div>
  </div>

  <script>
    let emails = [];
    let selectedId = null;
    let activeCategory = '';
    let urgentOnly = false;

    async function fetchStats() {
      const res = await fetch('/api/stats');
      const data = await res.json();
      document.getElementById('statTotal').textContent = data.total;
      document.getElementById('statUrgent').textContent = data.urgent_count;
      document.getElementById('statPending').textContent = data.pending_count;
      document.getElementById('statReplied').textContent = data.replied_count;
    }

    async function fetchEmails() {
      const params = new URLSearchParams();
      if (activeCategory) params.set('category', activeCategory);
      if (urgentOnly) params.set('urgent_only', 'true');
      const res = await fetch('/api/emails?' + params.toString());
      const data = await res.json();
      emails = data.emails || [];
      renderList();
      if (selectedId) {
        const found = emails.find(e => e.id === selectedId);
        if (found) renderDetail(found);
      } else if (emails.length > 0) {
        selectedId = emails[0].id;
        renderDetail(emails[0]);
      }
    }

    function setCategory(cat, btn) {
      activeCategory = cat;
      const buttons = document.querySelectorAll('.toolbar .btn[data-cat]');
      buttons.forEach(el => el.classList.remove('active'));
      btn.classList.add('active');
      fetchEmails();
    }

    function toggleUrgentOnly() {
      urgentOnly = !urgentOnly;
      document.getElementById('urgentToggle').classList.toggle('active', urgentOnly);
      fetchEmails();
    }

    function escapeHtml(text) {
      return String(text).replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }[c]));
    }

    function renderList() {
      const container = document.getElementById('inboxList');
      if (!emails.length) {
        container.innerHTML =
          '<div style="padding:20px" class="meta">No triaged emails match this filter.</div>';
        return;
      }
      container.innerHTML = emails.map(e => {
        const rowCls = [
          'email-row',
          e.is_urgent ? 'urgent' : '',
          e.id === selectedId ? 'selected' : ''
        ].filter(Boolean).join(' ');
        return `
        <div class="${rowCls}" onclick="selectEmail(${e.id})">
          <div class="row-top">
            <div class="badges">
              <span class="badge pri-${e.priority}">P${e.priority}</span>
              <span class="badge cat-${e.category}">${escapeHtml(e.category)}</span>
              ${e.is_urgent ? '<span class="badge pri-5">URGENT</span>' : ''}
            </div>
            <span class="meta">${escapeHtml(e.status)}</span>
          </div>
          <div class="subject">${escapeHtml(e.subject)}</div>
          <div class="meta">${escapeHtml(e.sender)} · ${escapeHtml(e.received_at)}</div>
        </div>
      `;
      }).join('');
    }

    function selectEmail(id) {
      selectedId = id;
      renderList();
      const found = emails.find(e => e.id === id);
      if (found) renderDetail(found);
    }

    function renderDetail(e) {
      const reasons = (e.reasons || []).map(r => `<li>${escapeHtml(r)}</li>`).join('');
      const noReplyNotice = (e.category === 'newsletter' || e.category === 'suspicious')
        ? '<p class="meta">No reply suggested for newsletter or suspicious emails.</p>'
        : '';
      document.getElementById('detailPane').innerHTML = `
        <div class="card">
          <div class="badges" style="margin-bottom:10px">
            <span class="badge pri-${e.priority}">Priority ${e.priority}/5</span>
            <span class="badge cat-${e.category}">${escapeHtml(e.category)}</span>
            <span class="badge pri-2">${escapeHtml(e.status)}</span>
          </div>
          <h2 style="margin:0 0 8px;font-size:1.15rem">${escapeHtml(e.subject)}</h2>
          <div class="meta">
            From: <strong>${escapeHtml(e.sender)}</strong> · ${escapeHtml(e.received_at)}
          </div>
          <p style="margin-top:14px;line-height:1.5">${escapeHtml(e.summary)}</p>
          <strong style="font-size:0.85rem">Signal & Security Breakdown</strong>
          <ul class="reasons-list">${reasons}</ul>
        </div>
        <div class="card">
          <strong style="display:block;margin-bottom:8px">Editable Draft Reply</strong>
          ${noReplyNotice}
          <textarea id="draftEditor">${escapeHtml(e.draft_reply || '')}</textarea>
          <div class="actions">
            <button class="btn success" onclick="updateStatus(${e.id}, 'replied')">
              Approve & Mark Replied
            </button>
            <button class="btn" onclick="updateStatus(${e.id}, 'reviewed')">Mark Reviewed</button>
            <button class="btn" onclick="updateStatus(${e.id}, 'archived')">Archive</button>
          </div>
        </div>
      `;
    }

    async function updateStatus(id, status) {
      const draft = document.getElementById('draftEditor')?.value ?? null;
      await fetch(`/api/emails/${id}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status, draft_reply: draft })
      });
      await refreshAll();
    }

    function openTriageModal() { document.getElementById('triageModal').classList.add('open'); }
    function closeTriageModal() { document.getElementById('triageModal').classList.remove('open'); }

    async function submitTriage() {
      const payload = {
        sender: document.getElementById('inSender').value,
        reply_to: document.getElementById('inReplyTo').value,
        subject: document.getElementById('inSubject').value,
        body: document.getElementById('inBody').value
      };
      const res = await fetch('/api/triage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        const data = await res.json();
        selectedId = data.email.id;
        closeTriageModal();
        await refreshAll();
      }
    }

    async function refreshAll() {
      await Promise.all([fetchStats(), fetchEmails()]);
    }

    refreshAll();
  </script>
</body>
</html>
"""


def create_app(
    *,
    config: AppConfig | None = None,
    db: Database | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    app_config = config or load_config()
    owns_db = db is None
    active_db = db or Database(app_config.database_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await active_db.initialize()
        try:
            yield
        finally:
            if owns_db:
                await active_db.close()

    api = FastAPI(
        title="Email Triage Bot",
        version=__version__,
        lifespan=lifespan,
    )
    api.state.config = app_config
    api.state.db = active_db
    api.state.transport = transport

    @api.get("/", response_class=HTMLResponse)
    async def inbox_ui() -> HTMLResponse:
        return HTMLResponse(content=_DASHBOARD_HTML)

    @api.get("/health")
    async def health() -> dict[str, Any]:
        stats = await active_db.get_stats()
        return {
            "status": "ok",
            "version": __version__,
            "provider": app_config.resolve_provider(),
            "total_emails": stats["total"],
        }

    @api.get("/api/stats")
    async def get_stats() -> dict[str, Any]:
        return await active_db.get_stats()

    @api.get("/api/emails")
    async def list_emails(
        urgent_only: bool = Query(default=False),
        category: str | None = Query(default=None),
        status: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        if category is not None and category not in VALID_CATEGORIES:
            raise HTTPException(status_code=400, detail=f"Invalid category: {category}")
        if status is not None and status not in VALID_STATUSES:
            raise HTTPException(status_code=400, detail=f"Invalid status: {status}")

        records = await active_db.list_emails(
            urgent_only=urgent_only,
            category=category,
            status=status,
            limit=limit,
        )
        return {"count": len(records), "emails": [rec.to_dict() for rec in records]}

    @api.post("/api/triage")
    async def triage_endpoint(payload: TriageRequest) -> dict[str, Any]:
        raw_dict = payload.model_dump(exclude_none=True)
        if not payload.raw_eml and not (payload.sender or payload.subject or payload.body):
            raise HTTPException(
                status_code=400,
                detail="Provide either `raw_eml` or email fields (`sender`, `subject`, `body`).",
            )
        parsed = parse_json_payload(raw_dict)
        client = httpx.AsyncClient(transport=transport) if transport is not None else None
        try:
            summary = await triage_emails(
                parsed,
                active_db,
                app_config,
                send_alerts=payload.send_alerts,
                http_client=client,
            )
        finally:
            if client is not None:
                await client.aclose()

        item = summary.items[0]
        return {
            "created": item.created,
            "alert_sent": item.alert_sent,
            "provider_used": item.provider_used,
            "email": item.record.to_dict(),
        }

    @api.post("/api/emails/{email_id}/status")
    async def update_email_status(
        email_id: int,
        payload: StatusUpdateRequest,
    ) -> dict[str, Any]:
        updated = await active_db.update_status(
            email_id,
            payload.status,
            draft_reply=payload.draft_reply,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Email #{email_id} not found.")
        return {"email": updated.to_dict()}

    return api
