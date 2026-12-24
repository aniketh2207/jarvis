"""Unit tests for Phase 3 FastAPI + WebSocket HUD daemon and event broadcaster."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import load_settings
from backend.daemon import HUD_STATES, HudEventBroadcaster, create_daemon_app
from backend.db.repository import JarvisRepository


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
        assert [set(n) for n in recent["todos"]] == [{"id", "text"}]
        assert recent["todos"][0]["text"] == "call the bank"

        # Every reply sends them again, so a change by voice shows up at once
        repo.complete_note(recent["todos"][0]["id"])
        broadcaster.emit_toast(status="ok", title="notes", message="Done, sir.")
        assert ws.receive_json()["type"] == "toast"
        assert ws.receive_json()["todos"] == []
