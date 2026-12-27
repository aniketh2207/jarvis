"""SQLite schema definition and connection helpers for Jarvis v1."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    raw_transcript TEXT NOT NULL,
    route TEXT NOT NULL CHECK (route IN ('local_fast_path', 'vertex_ai')),
    tool_name TEXT,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'unsupported', 'needs_confirmation')),
    error_message TEXT,
    latency_ms REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS workspaces (
    alias TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    open_in_background INTEGER NOT NULL DEFAULT 1 CHECK (open_in_background IN (0, 1))
);

CREATE TABLE IF NOT EXISTS cost_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    interaction_id INTEGER REFERENCES interactions(id) ON DELETE CASCADE,
    service TEXT NOT NULL CHECK (service IN ('vertex_ai', 'cloud_tts')),
    model_or_voice TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    thought_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    tts_chars INTEGER NOT NULL DEFAULT 0,
    web_request INTEGER NOT NULL DEFAULT 0,  -- 1 when the model could search the web
    web_searches INTEGER NOT NULL DEFAULT 0,
    watch_request INTEGER NOT NULL DEFAULT 0,  -- 1 for a picture sent by Watch Mode
    cost_usd REAL NOT NULL DEFAULT 0.0,
    cost_inr REAL NOT NULL DEFAULT 0.0,
    fx_rate_inr REAL NOT NULL DEFAULT 92.39
);

CREATE TABLE IF NOT EXISTS tool_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    tool TEXT NOT NULL,
    action TEXT NOT NULL,
    risk TEXT NOT NULL CHECK (risk IN ('read', 'reversible', 'destructive', 'unknown')),
    confirmed INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'unsupported', 'needs_confirmation'))
);

CREATE TABLE IF NOT EXISTS timers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT,
    is_reminder INTEGER NOT NULL DEFAULT 0 CHECK (is_reminder IN (0, 1)),
    duration_s INTEGER NOT NULL,
    due_at REAL NOT NULL,  -- Unix time
    announcements INTEGER NOT NULL DEFAULT 0,
    next_announce_at REAL  -- NULL once only the HUD should show it
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('note', 'todo')),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    done_at TEXT
);

CREATE TABLE IF NOT EXISTS chrome_profiles (
    nickname TEXT PRIMARY KEY,
    folder TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preferences (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_interactions_timestamp
    ON interactions(timestamp);

CREATE INDEX IF NOT EXISTS idx_cost_ledger_timestamp
    ON cost_ledger(timestamp);

CREATE INDEX IF NOT EXISTS idx_cost_ledger_interaction_id
    ON cost_ledger(interaction_id);
"""


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode, foreign keys, and busy_timeout."""
    target = str(db_path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Bring a database made by an older version up to date without touching its rows."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(cost_ledger)")}
    for column in ("web_request", "web_searches", "watch_request"):
        if column not in existing:
            conn.execute(f"ALTER TABLE cost_ledger ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")


def init_db(db_path: Path | str) -> Path:
    """Initialize all SQLite tables and indexes; returns the resolved database path."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        _add_missing_columns(conn)
        conn.commit()
    finally:
        conn.close()
    return Path(db_path) if str(db_path) != ":memory:" else Path(":memory:")
