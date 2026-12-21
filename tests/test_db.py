"""Unit tests for backend.db.schema and backend.db.repository."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from backend.db.repository import JarvisRepository
from backend.db.schema import get_connection, init_db


def test_init_db_sets_wal_and_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "jarvis_test.db"
    init_db(db_file)
    assert db_file.exists()

    conn = get_connection(db_file)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()

    assert str(journal_mode).lower() == "wal"
    assert busy_timeout == 5000
    assert foreign_keys == 1
    assert {"interactions", "workspaces", "cost_ledger"}.issubset(tables)


def test_interactions_crud_and_constraints(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    row_id = repo.log_interaction(
        raw_transcript="jarvis set volume to 40",
        route="local_fast_path",
        tool_name="volume",
        status="ok",
        latency_ms=18.4,
    )
    fetched = repo.get_interaction(row_id)
    assert fetched is not None
    assert fetched["raw_transcript"] == "jarvis set volume to 40"
    assert fetched["route"] == "local_fast_path"
    assert fetched["status"] == "ok"

    recent = repo.list_recent_interactions(limit=5)
    assert len(recent) == 1
    assert recent[0]["id"] == row_id

    with pytest.raises(sqlite3.IntegrityError):
        repo.log_interaction(
            raw_transcript="bad route",
            route="invalid_route",
            status="ok",
        )


def test_workspaces_crud(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    repo.upsert_workspace(alias="Jarvis Repo", path=r"E:\jarvis", open_in_background=True)

    ws = repo.get_workspace("  jarvis repo ")
    assert ws is not None
    assert ws["alias"] == "jarvis repo"
    assert ws["path"] == r"E:\jarvis"
    assert ws["open_in_background"] == 1

    repo.upsert_workspace(alias="jarvis repo", path=r"E:\jarvis-v2", open_in_background=False)
    updated = repo.get_workspace("jarvis repo")
    assert updated is not None
    assert updated["path"] == r"E:\jarvis-v2"
    assert updated["open_in_background"] == 0

    assert len(repo.list_workspaces()) == 1
    assert repo.delete_workspace("jarvis repo") is True
    assert repo.delete_workspace("jarvis repo") is False


def test_cost_ledger_and_monthly_rollup(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    ts_day1 = "2026-12-13T10:00:00.000Z"
    ts_other_month = "2026-11-30T23:59:00.000Z"

    i1 = repo.log_interaction(
        raw_transcript="run a voice systems check",
        route="vertex_ai",
        status="ok",
        latency_ms=1250.0,
        timestamp=ts_day1,
    )
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-2.5-flash",
        interaction_id=i1,
        input_tokens=120,
        output_tokens=30,
        thought_tokens=5,
        cached_tokens=0,
        cost_usd=0.0001,
        cost_inr=0.00865,
        fx_rate_inr=86.5,
        timestamp=ts_day1,
    )
    repo.log_cost(
        service="cloud_tts",
        model_or_voice="en-GB-Chirp3-HD-Charon",
        interaction_id=i1,
        tts_chars=42,
        cost_usd=0.0,
        cost_inr=0.0,
        fx_rate_inr=86.5,
        timestamp=ts_day1,
    )

    # Prior month record should be excluded from 2026-12 rollups
    repo.log_cost(
        service="cloud_tts",
        model_or_voice="en-GB-Chirp3-HD-Charon",
        tts_chars=500,
        cost_usd=0.0,
        cost_inr=0.0,
        timestamp=ts_other_month,
    )

    assert repo.get_daily_vertex_call_count("2026-12-13") == 1
    assert repo.get_monthly_tts_chars("2026-12") == 42

    summary = repo.get_monthly_summary("2026-12")
    assert summary["total_interactions"] == 1
    assert summary["vertex_calls"] == 1
    assert summary["tts_calls"] == 1
    assert summary["total_input_tokens"] == 120
    assert summary["total_output_tokens"] == 30
    assert summary["total_thought_tokens"] == 5
    assert summary["tts_chars_used"] == 42
    assert summary["chirp_free_tier_remaining"] == 1_000_000 - 42
    assert summary["total_cost_inr"] == pytest.approx(0.00865)


def test_chirp_free_tier_overage_calculation() -> None:
    # Fully within free tier
    usd, inr = JarvisRepository.calculate_tts_cost(
        tts_chars=500,
        monthly_chars_used_before=999_500,
        fx_rate_inr=86.5,
    )
    assert usd == 0.0
    assert inr == 0.0

    # Crosses 1,000,000 boundary: 200 free + 800 billable
    usd, inr = JarvisRepository.calculate_tts_cost(
        tts_chars=1_000,
        monthly_chars_used_before=999_800,
        fx_rate_inr=86.5,
        rate_per_million_usd=30.0,
    )
    expected_usd = (800 / 1_000_000.0) * 30.0
    assert usd == pytest.approx(expected_usd)
    assert inr == pytest.approx(expected_usd * 86.5)


def test_redact_old_interactions_preserves_cost_totals(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    repo = JarvisRepository(tmp_path / "jarvis_retention.db")
    old_ts = "2026-10-01T10:00:00.000Z"
    new_ts = "2026-12-15T10:00:00.000Z"

    old_id = repo.log_interaction(
        raw_transcript="secret old command",
        route="vertex_ai",
        status="error",
        error_message="sensitive error detail",
        timestamp=old_ts,
    )
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        interaction_id=old_id,
        input_tokens=500,
        output_tokens=100,
        cost_usd=0.0004,
        cost_inr=0.036956,
        fx_rate_inr=92.39,
        timestamp=old_ts,
    )
    new_id = repo.log_interaction(
        raw_transcript="recent command",
        route="local_fast_path",
        status="ok",
        timestamp=new_ts,
    )

    ref_now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    count = repo.redact_old_interactions(30, now=ref_now)
    assert count == 1

    old_row = repo.get_interaction(old_id)
    new_row = repo.get_interaction(new_id)
    assert old_row is not None
    assert old_row["raw_transcript"] == "[redacted]"
    assert old_row["error_message"] == "[redacted]"
    assert new_row is not None
    assert new_row["raw_transcript"] == "recent command"

    # Foreign-keyed cost_ledger rows remain completely intact
    summary = repo.get_monthly_summary("2026-10")
    assert summary["total_interactions"] == 1
    assert summary["vertex_calls"] == 1
    assert summary["total_input_tokens"] == 500
    assert summary["total_cost_inr"] == pytest.approx(0.036956)

    # Second run is idempotent
    assert repo.redact_old_interactions(30, now=ref_now) == 0


def test_daily_cap_counts_local_calendar_day_at_midnight_boundary(tmp_path: Path) -> None:
    from datetime import timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    repo = JarvisRepository(tmp_path / "jarvis_tz.db")

    # 2026-12-12 23:59:59 IST == 2026-12-12T18:29:59.000Z
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        timestamp="2026-12-12T18:29:59.000Z",
    )
    # 2026-12-13 00:00:00 IST == 2026-12-12T18:30:00.000Z
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        timestamp="2026-12-12T18:30:00.000Z",
    )
    # 2026-12-13 05:29:59 IST == 2026-12-12T23:59:59.000Z
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        timestamp="2026-12-12T23:59:59.000Z",
    )
    # 2026-12-13 23:59:59 IST == 2026-12-13T18:29:59.000Z
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        timestamp="2026-12-13T18:29:59.000Z",
    )
    # 2026-12-14 00:00:00 IST == 2026-12-13T18:30:00.000Z
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        timestamp="2026-12-13T18:30:00.000Z",
    )

    assert repo.get_daily_vertex_call_count(local_date="2026-12-12", tz=ist) == 1
    assert repo.get_daily_vertex_call_count(local_date="2026-12-13", tz=ist) == 3
    assert repo.get_daily_vertex_call_count(local_date="2026-12-14", tz=ist) == 1

    # Explicit UTC query still works when requested
    assert repo.get_daily_vertex_call_count(utc_date="2026-12-12") == 3
