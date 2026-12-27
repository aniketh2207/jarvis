"""CRUD and cost/usage rollup repository for Jarvis v1 SQLite database."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from backend.config import CHIRP_FREE_TIER_CHARS_PER_MONTH, DEFAULT_USD_TO_INR
from backend.db.schema import get_connection, init_db


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _current_utc_year_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _current_utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _utc_day_bounds(utc_date: str) -> tuple[str, str]:
    """Return half-open ISO-8601 UTC bounds [start, end) for indexed range queries."""
    dt = datetime.strptime(utc_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    next_dt = dt.replace(hour=0, minute=0, second=0, microsecond=0).toordinal() + 1
    end_dt = datetime.fromordinal(next_dt).replace(tzinfo=timezone.utc)
    return (
        dt.strftime("%Y-%m-%dT00:00:00.000Z"),
        end_dt.strftime("%Y-%m-%dT00:00:00.000Z"),
    )


def _local_day_bounds_utc(
    local_date: str | None = None,
    *,
    tz: tzinfo | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Return half-open UTC ISO-8601 bounds [start, end) for a local calendar day."""
    local_tz = tz or datetime.now().astimezone().tzinfo or timezone.utc
    if local_date is not None:
        base_local = datetime.strptime(local_date, "%Y-%m-%d").replace(tzinfo=local_tz)
    else:
        current = now.astimezone(local_tz) if now is not None else datetime.now(local_tz)
        base_local = datetime(current.year, current.month, current.day, tzinfo=local_tz)
    end_local = base_local + timedelta(days=1)
    start_utc = base_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    return (
        start_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        end_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
    )


def _utc_month_bounds(year_month: str) -> tuple[str, str]:
    """Return half-open ISO-8601 UTC bounds [start, end) for indexed month queries."""
    year_str, month_str = year_month.split("-", 1)
    year = int(year_str)
    month = int(month_str)
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc) if month == 12 else datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return (
        start.strftime("%Y-%m-%dT00:00:00.000Z"),
        end.strftime("%Y-%m-%dT00:00:00.000Z"),
    )


class JarvisRepository:
    """Thread-safe per-call SQLite repository for interactions, workspaces, and cost_ledger."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = db_path
        init_db(self.db_path)

    # ------------------------------------------------------------------
    # Interactions
    # ------------------------------------------------------------------
    def log_interaction(
        self,
        *,
        raw_transcript: str,
        route: str,
        status: str,
        tool_name: str | None = None,
        error_message: str | None = None,
        latency_ms: float = 0.0,
        timestamp: str | None = None,
    ) -> int:
        """Insert an interaction row and return its auto-incremented ID."""
        ts = timestamp or _utc_now_iso()
        conn = get_connection(self.db_path)
        try:
            cursor = conn.execute(
                """
                INSERT INTO interactions (
                    timestamp, raw_transcript, route, tool_name, status, error_message, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, raw_transcript, route, tool_name, status, error_message, latency_ms),
            )
            conn.commit()
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)
        finally:
            conn.close()

    def update_interaction(
        self,
        interaction_id: int,
        *,
        status: str,
        tool_name: str | None = None,
        error_message: str | None = None,
        latency_ms: float = 0.0,
    ) -> None:
        """Update status, error_message, and latency_ms for an existing interaction."""
        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                UPDATE interactions
                SET status = ?, tool_name = ?, error_message = ?, latency_ms = ?
                WHERE id = ?
                """,
                (status, tool_name, error_message, latency_ms, interaction_id),
            )
            conn.commit()
        finally:
            conn.close()

    def get_interaction(self, interaction_id: int) -> dict[str, Any] | None:
        """Fetch a single interaction record by ID."""
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM interactions WHERE id = ?",
                (interaction_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def list_recent_interactions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent interactions ordered newest-first."""
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM interactions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def redact_old_interactions(
        self,
        retention_days: int = 30,
        *,
        now: datetime | None = None,
    ) -> int:
        """Redact raw_transcript and error_message in rows older than retention_days.

        Does NOT delete rows so foreign-keyed cost_ledger totals remain intact.
        """
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1")
        ref_now = (now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc))
        cutoff = (ref_now - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        conn = get_connection(self.db_path)
        try:
            cursor = conn.execute(
                """
                UPDATE interactions
                SET
                    raw_transcript = '[redacted]',
                    error_message = CASE
                        WHEN error_message IS NOT NULL AND error_message != '[redacted]' THEN '[redacted]'
                        ELSE error_message
                    END
                WHERE timestamp < ?
                  AND (
                      raw_transcript != '[redacted]'
                      OR (error_message IS NOT NULL AND error_message != '[redacted]')
                  )
                """,
                (cutoff,),
            )
            conn.commit()
            return int(cursor.rowcount)
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Tool audit log (never holds transcript text)
    # ------------------------------------------------------------------
    def log_tool_call(
        self,
        *,
        tool: str,
        action: str,
        risk: str,
        confirmed: bool,
        status: str,
    ) -> None:
        """Record one tool call."""
        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO tool_audit (timestamp, tool, action, risk, confirmed, status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_utc_now_iso(), tool, action, risk, int(confirmed), status),
            )
            conn.commit()
        finally:
            conn.close()

    def list_recent_tool_calls(self, limit: int = 5) -> list[dict[str, Any]]:
        """Return the most recent tool calls ordered newest-first."""
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM tool_audit ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [{**dict(row), "confirmed": bool(row["confirmed"])} for row in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Timers and reminders (rows are deleted once finished or cancelled)
    # ------------------------------------------------------------------
    def _write(self, sql: str, params: tuple[Any, ...]) -> int:
        """Run one write statement and return the number of rows changed."""
        conn = get_connection(self.db_path)
        try:
            cursor = conn.execute(sql, params)
            conn.commit()
            return int(cursor.rowcount)
        finally:
            conn.close()

    def _read(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def add_timer(
        self, *, label: str | None, is_reminder: bool, duration_s: int, due_at: float
    ) -> None:
        self._write(
            """
            INSERT INTO timers (label, is_reminder, duration_s, due_at, next_announce_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (label, int(is_reminder), duration_s, due_at, due_at),
        )

    def list_timers(self) -> list[dict[str, Any]]:
        """Return all timers, soonest first."""
        return self._read("SELECT * FROM timers ORDER BY due_at, id")

    def list_due_timers(self, now: float) -> list[dict[str, Any]]:
        """Return timers that should be spoken now."""
        return self._read(
            "SELECT * FROM timers WHERE next_announce_at <= ? ORDER BY due_at, id", (now,)
        )

    def update_timer(
        self,
        timer_id: int,
        *,
        label: str | None = None,
        duration_s: int | None = None,
        due_at: float | None = None,
    ) -> None:
        """Rename a timer, or restart its countdown when `due_at` is given."""
        if label is not None:
            self._write("UPDATE timers SET label = ? WHERE id = ?", (label, timer_id))
        if due_at is not None:
            self._write(
                """
                UPDATE timers
                SET duration_s = COALESCE(?, duration_s), due_at = ?, next_announce_at = ?,
                    announcements = 0
                WHERE id = ?
                """,
                (duration_s, due_at, due_at, timer_id),
            )

    def mark_timer_announced(self, timer_id: int, *, next_announce_at: float | None) -> None:
        self._write(
            "UPDATE timers SET announcements = announcements + 1, next_announce_at = ? WHERE id = ?",
            (next_announce_at, timer_id),
        )

    def delete_timers(self, timer_ids: list[int]) -> None:
        for timer_id in timer_ids:
            self._write("DELETE FROM timers WHERE id = ?", (timer_id,))

    def silence_answered_timers(self) -> int:
        """Stop timers that rang from repeating; they stay on the HUD and can be snoozed."""
        return self._write(
            """
            UPDATE timers SET announcements = 2, next_announce_at = NULL
            WHERE announcements > 0 AND next_announce_at IS NOT NULL
            """,
            (),
        )

    def delete_answered_timers(self, *, include_missed: bool = False) -> int:
        """Delete timers that rang; missed ones stay on the HUD unless included."""
        return self._write(
            "DELETE FROM timers WHERE announcements > 0 AND (? OR next_announce_at IS NOT NULL)",
            (int(include_missed),),
        )

    # ------------------------------------------------------------------
    # Notes and to-dos (never exposed through the model's read_database tool)
    # ------------------------------------------------------------------
    def add_note(self, kind: str, text: str, *, created_at: str | None = None) -> None:
        self._write(
            "INSERT INTO notes (kind, text, created_at) VALUES (?, ?, ?)",
            (kind, text, created_at or _utc_now_iso()),
        )

    def list_notes(
        self,
        kind: str,
        *,
        include_done: bool = False,
        newest_first: bool = False,
        limit: int = -1,
    ) -> list[dict[str, Any]]:
        order = "DESC" if newest_first else "ASC"
        return self._read(
            f"SELECT * FROM notes WHERE kind = ? AND (? OR done_at IS NULL) ORDER BY id {order} LIMIT ?",
            (kind, int(include_done), limit),
        )

    def complete_note(self, note_id: int, *, done_at: str | None = None) -> None:
        self._write(
            "UPDATE notes SET done_at = ? WHERE id = ?",
            (done_at or _utc_now_iso(), note_id),
        )

    def change_note(self, note_id: int, text: str) -> None:
        self._write("UPDATE notes SET text = ? WHERE id = ?", (text, note_id))

    def delete_note(self, note_id: int) -> None:
        self._write("DELETE FROM notes WHERE id = ?", (note_id,))

    def restore_note(self, row: dict[str, Any]) -> None:
        """Put a note back exactly as it was, whether it was changed or deleted since."""
        self._write(
            "INSERT OR REPLACE INTO notes (id, kind, text, created_at, done_at) VALUES (?, ?, ?, ?, ?)",
            tuple(row[column] for column in ("id", "kind", "text", "created_at", "done_at")),
        )

    def delete_old_notes(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete old notes and finished to-dos; 0 days keeps everything. Open to-dos stay."""
        if retention_days <= 0:
            return 0
        ref_now = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
        cutoff = (ref_now - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%S")
        return self._write(
            """
            DELETE FROM notes
            WHERE (kind = 'note' AND created_at < ?) OR (kind = 'todo' AND done_at < ?)
            """,
            (cutoff, cutoff),
        )

    # ------------------------------------------------------------------
    # Preferences set by voice
    # ------------------------------------------------------------------
    def get_preference(self, name: str) -> str | None:
        rows = self._read("SELECT value FROM preferences WHERE name = ?", (name,))
        return str(rows[0]["value"]) if rows else None

    def set_preference(self, name: str, value: str | None) -> None:
        """Save a preference; None removes it."""
        if value is None:
            self._write("DELETE FROM preferences WHERE name = ?", (name,))
        else:
            self._write(
                "INSERT OR REPLACE INTO preferences (name, value) VALUES (?, ?)", (name, value)
            )

    def list_chrome_profiles(self) -> dict[str, str]:
        """Return the folder for each Chrome profile nickname, in the order they were set up."""
        rows = self._read("SELECT nickname, folder FROM chrome_profiles ORDER BY rowid")
        return {str(row["nickname"]): str(row["folder"]) for row in rows}

    def replace_chrome_profiles(self, profiles: dict[str, str]) -> None:
        """Save the nicknames chosen during setup instead of the earlier ones."""
        conn = get_connection(self.db_path)
        try:
            with conn:  # Both or neither
                conn.execute("DELETE FROM chrome_profiles")
                conn.executemany(
                    "INSERT INTO chrome_profiles (nickname, folder) VALUES (?, ?)", profiles.items()
                )
        finally:
            conn.close()

    def list_recent_errors(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return the most recent failed or unsupported interactions ordered newest-first."""
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT * FROM interactions
                WHERE status IN ('error', 'unsupported')
                ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def list_recent_costs(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return the most recent cost_ledger entries ordered newest-first."""
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM cost_ledger ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Workspaces
    # ------------------------------------------------------------------
    def upsert_workspace(
        self,
        *,
        alias: str,
        path: str,
        open_in_background: bool = True,
    ) -> None:
        """Create or update an allowlisted workspace alias."""
        normalized_alias = alias.strip().lower()
        if not normalized_alias:
            raise ValueError("Workspace alias cannot be empty")
        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO workspaces (alias, path, open_in_background)
                VALUES (?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    path = excluded.path,
                    open_in_background = excluded.open_in_background
                """,
                (normalized_alias, path, 1 if open_in_background else 0),
            )
            conn.commit()
        finally:
            conn.close()

    def get_workspace(self, alias: str) -> dict[str, Any] | None:
        """Lookup a workspace by case-insensitive alias."""
        normalized_alias = alias.strip().lower()
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM workspaces WHERE alias = ?",
                (normalized_alias,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def list_workspaces(self) -> list[dict[str, Any]]:
        """List all registered workspaces ordered by alias."""
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM workspaces ORDER BY alias ASC"
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def delete_workspace(self, alias: str) -> bool:
        """Delete a workspace alias; returns True if a row was removed."""
        normalized_alias = alias.strip().lower()
        conn = get_connection(self.db_path)
        try:
            cursor = conn.execute(
                "DELETE FROM workspaces WHERE alias = ?",
                (normalized_alias,),
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Cost Ledger & Rollup Queries
    # ------------------------------------------------------------------
    @staticmethod
    def calculate_tts_cost(
        *,
        tts_chars: int,
        monthly_chars_used_before: int,
        fx_rate_inr: float,
        free_tier_limit: int = CHIRP_FREE_TIER_CHARS_PER_MONTH,
        rate_per_million_usd: float = 30.0,
    ) -> tuple[float, float]:
        """Compute (cost_usd, cost_inr) for Chirp 3: HD respecting the 1M chars/month free tier."""
        if tts_chars <= 0:
            return (0.0, 0.0)
        remaining_free = max(0, free_tier_limit - max(0, monthly_chars_used_before))
        billable_chars = max(0, tts_chars - remaining_free)
        if billable_chars == 0:
            return (0.0, 0.0)
        cost_usd = (billable_chars / 1_000_000.0) * rate_per_million_usd
        cost_inr = cost_usd * fx_rate_inr
        return (round(cost_usd, 8), round(cost_inr, 6))

    def log_cost(
        self,
        *,
        service: str,
        model_or_voice: str,
        interaction_id: int | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        thought_tokens: int = 0,
        cached_tokens: int = 0,
        tts_chars: int = 0,
        web_request: bool = False,
        web_searches: int = 0,
        watch_request: bool = False,
        cost_usd: float = 0.0,
        cost_inr: float = 0.0,
        fx_rate_inr: float = DEFAULT_USD_TO_INR,
        timestamp: str | None = None,
    ) -> int:
        """Insert a metered cloud call record into `cost_ledger` and return its ID."""
        ts = timestamp or _utc_now_iso()
        conn = get_connection(self.db_path)
        try:
            cursor = conn.execute(
                """
                INSERT INTO cost_ledger (
                    timestamp, interaction_id, service, model_or_voice,
                    input_tokens, output_tokens, thought_tokens, cached_tokens,
                    tts_chars, web_request, web_searches, watch_request,
                    cost_usd, cost_inr, fx_rate_inr
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    interaction_id,
                    service,
                    model_or_voice,
                    input_tokens,
                    output_tokens,
                    thought_tokens,
                    cached_tokens,
                    tts_chars,
                    int(web_request),
                    web_searches,
                    int(watch_request),
                    cost_usd,
                    cost_inr,
                    fx_rate_inr,
                ),
            )
            conn.commit()
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)
        finally:
            conn.close()

    def count_web_requests_today(self, *, now: datetime | None = None) -> int:
        """Count the questions that could search the web today (local calendar day)."""
        rows = self._read(
            """
            SELECT COUNT(*) AS cnt FROM cost_ledger
            WHERE web_request = 1 AND timestamp >= ? AND timestamp < ?
            """,
            _local_day_bounds_utc(now=now),
        )
        return int(rows[0]["cnt"])

    def count_watch_pictures_today(self, *, now: datetime | None = None) -> int:
        """Count the pictures Watch Mode sent today (local calendar day)."""
        rows = self._read(
            """
            SELECT COUNT(*) AS cnt FROM cost_ledger
            WHERE watch_request = 1 AND timestamp >= ? AND timestamp < ?
            """,
            _local_day_bounds_utc(now=now),
        )
        return int(rows[0]["cnt"])

    def count_web_searches_this_month(self) -> int:
        """Count Google searches this month; one question can use several."""
        rows = self._read(
            """
            SELECT COALESCE(SUM(web_searches), 0) AS cnt FROM cost_ledger
            WHERE timestamp >= ? AND timestamp < ?
            """,
            _utc_month_bounds(_current_utc_year_month()),
        )
        return int(rows[0]["cnt"])

    def get_daily_vertex_call_count(
        self,
        utc_date: str | None = None,
        *,
        local_date: str | None = None,
        tz: tzinfo | None = None,
        now: datetime | None = None,
    ) -> int:
        """Count Vertex AI calls for today's local calendar day (or explicit UTC/local date).

        Pictures sent by Watch Mode are left out, because they have a limit of their own.
        Timestamps remain stored in UTC; local calendar boundaries are converted to UTC
        half-open ranges so indexed lookups stay fast.
        """
        if utc_date is not None:
            start_ts, end_ts = _utc_day_bounds(utc_date)
        else:
            start_ts, end_ts = _local_day_bounds_utc(local_date, tz=tz, now=now)
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM cost_ledger
                WHERE service = 'vertex_ai' AND watch_request = 0
                  AND timestamp >= ? AND timestamp < ?
                """,
                (start_ts, end_ts),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0
        finally:
            conn.close()

    def get_monthly_tts_chars(self, year_month: str | None = None) -> int:
        """Return total Cloud TTS characters used in a given UTC month (YYYY-MM) using an indexed range."""
        target_month = year_month or _current_utc_year_month()
        start_ts, end_ts = _utc_month_bounds(target_month)
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(tts_chars), 0) AS total_chars
                FROM cost_ledger
                WHERE service = 'cloud_tts' AND timestamp >= ? AND timestamp < ?
                """,
                (start_ts, end_ts),
            ).fetchone()
            return int(row["total_chars"]) if row is not None else 0
        finally:
            conn.close()

    @staticmethod
    def _build_monthly_summary_from_conn(
        conn: Any,
        target_month: str,
        chirp_free_tier_limit: int,
    ) -> dict[str, Any]:
        start_ts, end_ts = _utc_month_bounds(target_month)
        interactions_row = conn.execute(
            """
            SELECT COUNT(*) AS total_interactions
            FROM interactions
            WHERE timestamp >= ? AND timestamp < ?
            """,
            (start_ts, end_ts),
        ).fetchone()

        ledger_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN service = 'vertex_ai' THEN 1 ELSE 0 END), 0) AS vertex_calls,
                COALESCE(SUM(CASE WHEN service = 'cloud_tts' THEN 1 ELSE 0 END), 0) AS tts_calls,
                COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(thought_tokens), 0) AS total_thought_tokens,
                COALESCE(SUM(cached_tokens), 0) AS total_cached_tokens,
                COALESCE(SUM(tts_chars), 0) AS tts_chars_used,
                COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd,
                COALESCE(SUM(cost_inr), 0.0) AS total_cost_inr
            FROM cost_ledger
            WHERE timestamp >= ? AND timestamp < ?
            """,
            (start_ts, end_ts),
        ).fetchone()

        tts_chars_used = int(ledger_row["tts_chars_used"])
        return {
            "year_month": target_month,
            "total_interactions": int(interactions_row["total_interactions"]),
            "vertex_calls": int(ledger_row["vertex_calls"]),
            "tts_calls": int(ledger_row["tts_calls"]),
            "total_input_tokens": int(ledger_row["total_input_tokens"]),
            "total_output_tokens": int(ledger_row["total_output_tokens"]),
            "total_thought_tokens": int(ledger_row["total_thought_tokens"]),
            "total_cached_tokens": int(ledger_row["total_cached_tokens"]),
            "tts_chars_used": tts_chars_used,
            "chirp_free_tier_limit": chirp_free_tier_limit,
            "chirp_free_tier_remaining": max(0, chirp_free_tier_limit - tts_chars_used),
            "total_cost_usd": round(float(ledger_row["total_cost_usd"]), 8),
            "total_cost_inr": round(float(ledger_row["total_cost_inr"]), 6),
        }

    def get_reply_times(self, limit: int = 100) -> dict[str, dict[str, Any]]:
        """Return typical (p50) and slow (p95) milliseconds until Jarvis's first word.

        Counted from when the user's words were captured, over the latest spoken replies.
        """
        times: dict[str, dict[str, Any]] = {}
        for name, route in (("local", "local_fast_path"), ("model", "vertex_ai")):
            rows = self._read(
                """
                SELECT latency_ms FROM interactions
                WHERE route = ? AND status IN ('ok', 'needs_confirmation') AND latency_ms > 0
                  AND raw_transcript NOT IN ('[wake-only]', '[timer]', '[alert]', '[watch]')
                ORDER BY id DESC LIMIT ?
                """,
                (route, limit),
            )
            ordered = sorted(float(row["latency_ms"]) for row in rows)
            count = len(ordered)
            times[name] = {
                "count": count,
                # Nearest rank: the smallest value that covers the given share of replies
                "p50_ms": round(ordered[(count * 50 + 99) // 100 - 1]) if count else None,
                "p95_ms": round(ordered[(count * 95 + 99) // 100 - 1]) if count else None,
            }
        return times

    def get_today_summary(
        self, *, tz: tzinfo | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        """Return the commands and spending of the local calendar day, for the HUD."""
        local_tz = tz or datetime.now().astimezone().tzinfo or timezone.utc
        current = now.astimezone(local_tz) if now is not None else datetime.now(local_tz)
        day_start, day_end = _local_day_bounds_utc(tz=local_tz, now=current)
        week_start, _ = _local_day_bounds_utc(tz=local_tz, now=current - timedelta(days=7))

        counts = self._read(
            """
            SELECT COUNT(*) AS commands,
                   COALESCE(SUM(status = 'ok'), 0) AS ok,
                   COALESCE(SUM(status IN ('error', 'unsupported')), 0) AS failed
            FROM interactions
            WHERE timestamp >= ? AND timestamp < ?
              AND raw_transcript NOT IN ('[wake-only]', '[timer]', '[alert]', '[watch]')
            """,
            (day_start, day_end),
        )[0]

        def local_time(row: dict[str, Any]) -> datetime:
            return datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).astimezone(local_tz)

        spent = {"ai": 0.0, "web": 0.0, "voice": 0.0}
        by_hour = [0.0] * (current.hour + 1)
        earlier_days: dict[Any, float] = {}
        for row in self._read(
            """
            SELECT timestamp, service, web_request, cost_inr FROM cost_ledger
            WHERE timestamp >= ? AND timestamp < ?
            """,
            (week_start, day_end),
        ):
            when, cost = local_time(row), float(row["cost_inr"])
            if when.date() != current.date():
                earlier_days[when.date()] = earlier_days.get(when.date(), 0.0) + cost
                continue
            kind = "voice" if row["service"] == "cloud_tts" else "web" if row["web_request"] else "ai"
            spent[kind] += cost
            by_hour[min(when.hour, current.hour)] += cost

        total = 0.0
        running_total = []
        for cost in by_hour:
            total += cost
            running_total.append(round(total, 4))
        return {
            "commands": int(counts["commands"]),
            "ok": int(counts["ok"]),
            "failed": int(counts["failed"]),
            "cost_inr": round(total, 4),
            "ai_cost_inr": round(spent["ai"], 4),
            "web_cost_inr": round(spent["web"], 4),
            "voice_cost_inr": round(spent["voice"], 4),
            # Over the days of the past week on which Jarvis was used; None when there were none
            "average_cost_inr": (
                round(sum(earlier_days.values()) / len(earlier_days), 4) if earlier_days else None
            ),
            "cost_by_hour_inr": running_total,
        }

    def get_monthly_summary(
        self,
        year_month: str | None = None,
        chirp_free_tier_limit: int = CHIRP_FREE_TIER_CHARS_PER_MONTH,
    ) -> dict[str, Any]:
        """Aggregate monthly interactions, INR/USD spend, tokens, and Chirp 3: HD free-tier status."""
        target_month = year_month or _current_utc_year_month()
        conn = get_connection(self.db_path)
        try:
            return self._build_monthly_summary_from_conn(conn, target_month, chirp_free_tier_limit)
        finally:
            conn.close()

    def get_telemetry_snapshot(
        self,
        *,
        chirp_free_tier_limit: int = CHIRP_FREE_TIER_CHARS_PER_MONTH,
        year_month: str | None = None,
        utc_date: str | None = None,
        local_date: str | None = None,
        tz: tzinfo | None = None,
        now: datetime | None = None,
    ) -> tuple[dict[str, Any], int]:
        """Fetch (monthly_summary, daily_vertex_calls) using a single SQLite connection."""
        target_month = year_month or _current_utc_year_month()
        if utc_date is not None:
            day_start, day_end = _utc_day_bounds(utc_date)
        else:
            day_start, day_end = _local_day_bounds_utc(local_date, tz=tz, now=now)
        conn = get_connection(self.db_path)
        try:
            summary = self._build_monthly_summary_from_conn(conn, target_month, chirp_free_tier_limit)
            day_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM cost_ledger
                WHERE service = 'vertex_ai' AND watch_request = 0
                  AND timestamp >= ? AND timestamp < ?
                """,
                (day_start, day_end),
            ).fetchone()
            vertex_today = int(day_row["cnt"]) if day_row is not None else 0
            return summary, vertex_today
        finally:
            conn.close()
