"""Shared activity log used by every agent."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log_activity(
    conn: sqlite3.Connection,
    agent: str,
    action: str,
    detail: str = "",
    meta: dict | None = None,
) -> None:
    conn.execute(
        "INSERT INTO activity (ts, agent, action, detail, meta) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), agent, action, detail, json.dumps(meta) if meta else None),
    )
