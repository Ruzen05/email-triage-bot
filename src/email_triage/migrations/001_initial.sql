CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS triaged_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_uid TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    received_at TEXT NOT NULL,
    category TEXT NOT NULL CHECK (
        category IN (
            'urgent',
            'action_required',
            'billing',
            'meeting',
            'newsletter',
            'fyi',
            'suspicious'
        )
    ),
    priority INTEGER NOT NULL CHECK (priority BETWEEN 1 AND 5),
    is_urgent INTEGER NOT NULL DEFAULT 0 CHECK (is_urgent IN (0, 1)),
    summary TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    draft_reply TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'reviewed', 'archived', 'replied')
    ),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_triaged_emails_category
    ON triaged_emails (category);

CREATE INDEX IF NOT EXISTS idx_triaged_emails_priority_created
    ON triaged_emails (priority DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_triaged_emails_status
    ON triaged_emails (status);

CREATE TABLE IF NOT EXISTS sender_rules (
    pattern TEXT PRIMARY KEY,
    category TEXT CHECK (
        category IS NULL OR category IN (
            'urgent',
            'action_required',
            'billing',
            'meeting',
            'newsletter',
            'fyi',
            'suspicious'
        )
    ),
    priority_boost INTEGER NOT NULL DEFAULT 0,
    is_vip INTEGER NOT NULL DEFAULT 0 CHECK (is_vip IN (0, 1))
);
