"""Unit tests for Phase 3 FastAPI + WebSocket HUD daemon and event broadcaster."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.config import load_settings
from backend.daemon import HUD_STATES, HudEventBroadcaster, create_daemon_app
from backend.db.repository import JarvisRepository
from backend.main import run_daemon


def test_broadcaster_state_validation_and_toast_payload() -> None:
    broadcaster = HudEventBroadcaster()
    assert HUD_STATES == {"idle", "listening", "thinking", "speaking", "error"}

    for state in ("idle", "listening", "thinking", "speaking", "error"):
        ev = broadcaster.emit_state(state, f"state={state}")  # type: ignore[arg-type]
        assert ev["type"] == "state"
        assert ev["state"] == state
        assert broadcaster.current_state == state

    with pytest.raises(ValueError, match="Invalid HUD state"):
        broadcaster.emit_state("unknown")  # type: ignore[arg-type]

    toast = broadcaster.emit_toast(
        status="ok",
        title="Volume",
        message="Volume set to 40 percent, sir.",
        transcript="set volume to 40",
        route="local_fast_path",
        cost_inr=0.0,
        latency_ms=42.3,
        duration_ms=4500,
    )
    assert toast["type"] == "toast"
    assert toast["status"] == "ok"
    assert toast["transcript"] == "set volume to 40"
    assert toast["duration_ms"] == 4500
    assert toast["cost_inr"] == 0.0


def test_daemon_websocket_sync_trigger_and_broadcast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "jarvis_hud.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(db_file)
    for _ in range(6):
        repo.log_tool_call(
            tool="volume", action="set", risk="reversible", confirmed=False, status="ok"
        )
    broadcaster = HudEventBroadcaster()
    app = create_daemon_app(broadcaster=broadcaster, repository=repo, settings=settings)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["voice_loop_alive"] is False

        cors_ok = client.get("/recent", headers={"Origin": "http://tauri.localhost"})
        assert cors_ok.status_code == 200
        assert cors_ok.headers.get("access-control-allow-origin") == "http://tauri.localhost"

        cors_bad = client.get("/recent", headers={"Origin": "https://evil.example"})
        assert cors_bad.headers.get("access-control-allow-origin") is None

        cost = client.get("/cost-summary")
        assert cost.status_code == 200
        assert cost.json()["chirp_free_tier_limit"] == 1_000_000

        telem = client.get("/telemetry")
        assert telem.status_code == 200
        assert "cpu_percent" in telem.json()
        assert "ram_percent" in telem.json()
        assert "vram_percent" in telem.json()
        assert "vram_used_gb" in telem.json()
        assert "vram_total_gb" in telem.json()

        recent = client.get("/recent")
        assert recent.status_code == 200
        assert isinstance(recent.json(), list)

        with client.websocket_connect("/ws") as ws:
            initial = ws.receive_json()
            assert initial["type"] == "state"
            assert initial["state"] == "idle"

            init_telem = ws.receive_json()
            assert init_telem["type"] == "telemetry"

            init_recent = ws.receive_json()
            assert init_recent["type"] == "recent"
            assert isinstance(init_recent["items"], list)
            assert [a["id"] for a in init_recent["actions"]] == [6, 5, 4, 3, 2]

            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

            ws.send_json({"type": "trigger_listen"})
            ack = ws.receive_json()
            assert ack == {"type": "ack", "action": "trigger_listen", "accepted": True}
            assert broadcaster.manual_trigger_event.is_set() is True

            # Busy state must ignore trigger_listen and not queue a later click
            broadcaster.manual_trigger_event.clear()
            broadcaster.emit_state("speaking", "Hello sir.")
            state_msg = ws.receive_json()
            assert state_msg["type"] == "state"
            assert state_msg["state"] == "speaking"

            ws.send_json({"type": "trigger_listen"})
            busy_ack = ws.receive_json()
            assert busy_ack["type"] == "ack"
            assert busy_ack["action"] == "trigger_listen"
            assert busy_ack["accepted"] is False
            assert broadcaster.manual_trigger_event.is_set() is False

            broadcaster.emit_audio_level(0.75, source="tts")
            level_msg = ws.receive_json()
            assert level_msg["type"] == "audio_level"
            assert level_msg["level"] == 0.75

            broadcaster.emit_toast(
                status="unsupported",
                title="Focus Assist",
                message="Windows 11 restricts Focus Assist.",
                route="local_fast_path",
            )
            toast_msg = ws.receive_json()
            assert toast_msg["type"] == "toast"
            assert toast_msg["status"] == "unsupported"
            assert toast_msg["duration_ms"] == 4500

            recent_push = ws.receive_json()
            assert recent_push["type"] == "recent"
            assert len(recent_push["actions"]) == 5

        with pytest.raises(Exception):
            with client.websocket_connect(
                "/ws", headers={"Origin": "https://evil.example"}
            ):
                pass


def test_recent_endpoint_clamps_limit_1_to_50(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "jarvis_clamp.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(db_file)
    for i in range(60):
        repo.log_interaction(
            raw_transcript=f"cmd {i}",
            route="local_fast_path",
            status="ok",
        )
    app = create_daemon_app(
        broadcaster=HudEventBroadcaster(),
        repository=repo,
        settings=settings,
    )
    with TestClient(app) as client:
        assert len(client.get("/recent?limit=-5").json()) == 1
        assert len(client.get("/recent?limit=0").json()) == 1
        assert len(client.get("/recent?limit=10").json()) == 10
        assert len(client.get("/recent?limit=200").json()) == 50


def test_hud_gets_the_newest_notes_and_open_todos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "jarvis_hud.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(db_file)
    for number in range(1, 8):
        repo.add_note("note", f"note {number}")
    repo.add_note("todo", "buy milk")
    repo.add_note("todo", "call the bank")
    repo.complete_note(repo.list_notes("todo")[0]["id"])
    broadcaster = HudEventBroadcaster()
    app = create_daemon_app(broadcaster=broadcaster, repository=repo, settings=settings)

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()  # state
        ws.receive_json()  # telemetry
        recent = ws.receive_json()
        assert [n["text"] for n in recent["notes"]] == [f"note {n}" for n in (7, 6, 5, 4, 3)]
        assert [set(n) for n in recent["todos"]] == [{"id", "text", "created_at"}]
        assert recent["open_todos"] == 1
        assert recent["todos"][0]["text"] == "call the bank"

        # Every reply sends them again, so a change by voice shows up at once
        repo.complete_note(recent["todos"][0]["id"])
        broadcaster.emit_toast(status="ok", title="notes", message="Done, sir.")
        assert ws.receive_json()["type"] == "toast"
        assert ws.receive_json()["todos"] == []


INDIA = timezone(timedelta(hours=5, minutes=30))


def test_today_summary_counts_the_local_day(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis_hud.db")
    now = datetime(2026, 12, 24, 10, 15, tzinfo=INDIA)

    def at(day: int, hour: int) -> str:
        utc = datetime(2026, 12, day, hour, 5, tzinfo=INDIA).astimezone(timezone.utc)
        return utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    empty = repo.get_today_summary(tz=INDIA, now=now)
    assert (empty["commands"], empty["cost_inr"], empty["average_cost_inr"]) == (0, 0.0, None)
    assert empty["cost_by_hour_inr"] == [0.0] * 11

    for text, status, day, hour in [
        ("what time is it", "ok", 24, 1),  # Still the 23rd in UTC
        ("close notepad", "error", 24, 9),
        ("close chrome", "needs_confirmation", 24, 9),
        ("[wake-only]", "ok", 24, 9),
        ("[timer]", "ok", 24, 9),
        ("yesterday", "ok", 23, 23),
    ]:
        repo.log_interaction(
            raw_transcript=text, route="local_fast_path", status=status, timestamp=at(day, hour)
        )
    for service, web, cost, day, hour in [
        ("vertex_ai", False, 0.10, 24, 1),
        ("vertex_ai", True, 0.25, 24, 9),
        ("cloud_tts", False, 0.05, 24, 10),
        ("vertex_ai", False, 0.30, 23, 12),
        ("vertex_ai", False, 0.10, 20, 12),
        ("vertex_ai", False, 9.00, 10, 12),  # Older than a week
    ]:
        repo.log_cost(
            service=service, model_or_voice="x", web_request=web, cost_inr=cost, timestamp=at(day, hour)
        )

    today = repo.get_today_summary(tz=INDIA, now=now)
    assert (today["commands"], today["ok"], today["failed"]) == (3, 1, 1)
    assert today["cost_inr"] == pytest.approx(0.40)
    assert (today["ai_cost_inr"], today["web_cost_inr"], today["voice_cost_inr"]) == (0.10, 0.25, 0.05)
    assert today["average_cost_inr"] == pytest.approx(0.20)
    assert today["cost_by_hour_inr"] == [0.0] + [0.1] * 8 + [0.35, 0.4]


def test_telemetry_says_what_jarvis_can_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "jarvis_hud.db"
    for name, value in {
        "DB_PATH": str(db_file),
        "GOOGLE_CLOUD_PROJECT": "",
        "WEB_ANSWERS": "false",
        "SCREEN_QUESTIONS": "true",
        "SPOKEN_ALERTS": "false",
    }.items():
        monkeypatch.setenv(name, value)
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    broadcaster = HudEventBroadcaster()
    app = create_daemon_app(
        broadcaster=broadcaster, repository=JarvisRepository(db_file), settings=settings
    )
    with TestClient(app) as client:
        before = client.get("/telemetry").json()
        broadcaster.set_voice_loop_alive(True)
        after = client.get("/telemetry").json()
    assert before["abilities"] == {
        "voice": False, "ai": False, "web": False, "screen": True, "alerts": False
    }
    assert after["abilities"]["voice"] is True
    assert after["uptime_s"] >= 0
    assert after["today"]["commands"] == 0


def test_the_hud_knows_the_project_from_the_google_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "")
    seen: list[object] = []

    def serve(app: object, **_options: object) -> None:
        with TestClient(app) as client:  # type: ignore[arg-type]
            seen.append(client.get("/telemetry").json()["abilities"]["ai"])

    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=serve))
    monkeypatch.setattr("backend.main.run_voice_loop", lambda **_options: None)
    run_daemon(
        settings=load_settings(env_path=tmp_path / "nonexistent.env"),
        repo=JarvisRepository(tmp_path / "jarvis.db"),
        brain=SimpleNamespace(project_id="made-up-project"),  # type: ignore[arg-type]
        tts=SimpleNamespace(),  # type: ignore[arg-type]
        fast_path=SimpleNamespace(watch=None),  # type: ignore[arg-type]
        ws_port=0,
    )
    assert seen == [True]
