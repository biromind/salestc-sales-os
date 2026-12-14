"""SQLite storage for the SalesTC sales agents.

One local database holds leads, tasks, email drafts, social posts, activity and
daily reports. No server or ORM required.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from core.config import BASE_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leads (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    company             TEXT NOT NULL,
    website             TEXT,
    contact_name        TEXT,
    role                TEXT,
    email               TEXT,
    phone               TEXT,
    country             TEXT,
    trade_type          TEXT,
    source              TEXT,
    status              TEXT NOT NULL DEFAULT 'new',
    notes               TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    last_contacted_at   TEXT,
    next_followup_date  TEXT,
    score               INTEGER NOT NULL DEFAULT 0,
    tier                TEXT NOT NULL DEFAULT 'C',
    email_status        TEXT NOT NULL DEFAULT 'unverified',
    email_check         TEXT,
    email_checked_at    TEXT,
    last_enriched_at    TEXT,
    UNIQUE (email)
);

CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
CREATE INDEX IF NOT EXISTS idx_leads_followup ON leads(next_followup_date);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key   TEXT UNIQUE,
    title        TEXT NOT NULL,
    detail       TEXT,
    category     TEXT NOT NULL DEFAULT 'admin',
    agent        TEXT NOT NULL DEFAULT 'manager',
    priority     INTEGER NOT NULL DEFAULT 2,
    due_date     TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open',
    related_type TEXT,
    related_id   INTEGER,
    created_at   TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date, status);

CREATE TABLE IF NOT EXISTS email_drafts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id           INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    to_email          TEXT NOT NULL,
    subject           TEXT NOT NULL,
    body              TEXT NOT NULL,
    sequence_step     INTEGER NOT NULL DEFAULT 1,
    template          TEXT,
    status            TEXT NOT NULL DEFAULT 'draft',
    scheduled_for     TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT,
    approved_at       TEXT,
    sent_at           TEXT,
    message_id        TEXT,
    unsubscribe_token TEXT,
    error             TEXT
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON email_drafts(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_drafts_open
    ON email_drafts(lead_id, sequence_step)
    WHERE status IN ('draft', 'approved', 'sending');

CREATE TABLE IF NOT EXISTS email_replies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT NOT NULL UNIQUE,
    lead_id     INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    from_email  TEXT,
    subject     TEXT,
    received_at TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS social_posts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    platform       TEXT NOT NULL,
    body           TEXT NOT NULL,
    media_note     TEXT,
    hashtags       TEXT,
    status         TEXT NOT NULL DEFAULT 'draft',
    scheduled_for  TEXT,
    published_at   TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    agent   TEXT NOT NULL,
    action  TEXT NOT NULL,
    detail  TEXT,
    meta    TEXT
);

CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity(ts);

CREATE TABLE IF NOT EXISTS suppression (
    email       TEXT PRIMARY KEY,
    reason      TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date  TEXT NOT NULL UNIQUE,
    summary      TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS domain_checks (
    domain      TEXT PRIMARY KEY,
    has_mx      INTEGER NOT NULL,
    detail      TEXT,
    checked_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_batches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT,
    source      TEXT,
    rows        INTEGER NOT NULL DEFAULT 0,
    imported    INTEGER NOT NULL DEFAULT 0,
    duplicates  INTEGER NOT NULL DEFAULT 0,
    invalid     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "plan_time": "08:00",
    "digest_time": "18:00",
    "daily_email_cap": "25",
    "daily_lead_target": "10",
    "sending_paused": "0",
    "reply_check_days": "14",
}


def db_path() -> Path:
    raw = os.environ.get("SALES_DB", "data/sales.db")
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


LEAD_MIGRATIONS = {
    "score": "INTEGER NOT NULL DEFAULT 0",
    "tier": "TEXT NOT NULL DEFAULT 'C'",
    "email_status": "TEXT NOT NULL DEFAULT 'unverified'",
    "email_check": "TEXT",
    "email_checked_at": "TEXT",
    "last_enriched_at": "TEXT",
}

DRAFT_MIGRATIONS = {
    "template": "TEXT",
    "updated_at": "TEXT",
    "message_id": "TEXT",
    "unsubscribe_token": "TEXT",
}


def apply_migrations(conn: sqlite3.Connection) -> None:
    """Add later-step columns to databases created by earlier steps."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(leads)")}
    for column, ddl in LEAD_MIGRATIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {column} {ddl}")
    conn.execute(
        "UPDATE leads SET email_status = 'missing' "
        "WHERE (email IS NULL OR email = '') AND email_status = 'unverified'"
    )

    existing = {row["name"] for row in conn.execute("PRAGMA table_info(email_drafts)")}
    for column, ddl in DRAFT_MIGRATIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE email_drafts ADD COLUMN {column} {ddl}")


def init_db() -> Path:
    import secrets

    with get_conn() as conn:
        conn.executescript(SCHEMA)
        apply_migrations(conn)
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("unsubscribe_secret", secrets.token_urlsafe(32)),
        )
    return db_path()


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows) -> list[dict]:
    return [dict(row) for row in rows]


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
