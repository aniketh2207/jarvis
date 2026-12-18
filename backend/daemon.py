"""FastAPI + WebSocket daemon and thread-safe HUD event broadcaster for Jarvis v1."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Literal

import psutil
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from backend.config import Settings
from backend.db.repository import JarvisRepository

logger = logging.getLogger(__name__)

HudState = Literal["idle", "listening", "thinking", "speaking", "error"]
HUD_STATES = frozenset({"idle", "listening", "thinking", "speaking", "error"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def collect_live_telemetry(
    repository: JarvisRepository,
    settings: Settings,
) -> dict[str, Any]:
    """Read non-blocking system metrics and cost telemetry for the Stark HUD."""
    cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
    vm = psutil.virtual_memory()
    ram_pct = round(float(vm.percent), 1)
    ram_used_gb = round(vm.used / (1024 ** 3), 1)
    ram_total_gb = round(vm.total / (1024 ** 3), 1)

    system_drive = os.getenv("SystemDrive", "C:") + "\\"
    disk = psutil.disk_usage(system_drive)
    disk_pct = round(float(disk.percent), 1)
    disk_free_gb = round(disk.free / (1024 ** 3), 1)

    batt = psutil.sensors_battery()
    battery_pct = round(float(batt.percent), 1) if batt is not None else None
    power_plugged = bool(batt.power_plugged) if batt is not None else None

    summary = repository.get_monthly_summary(
        chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month
    )
    vertex_today = repository.get_daily_vertex_call_count()

    return {
        "type": "telemetry",
        "cpu_percent": cpu_pct,
        "ram_percent": ram_pct,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "disk_percent": disk_pct,
        "disk_free_gb": disk_free_gb,
        "battery_percent": battery_pct,
        "power_plugged": power_plugged,
        "vertex_today": vertex_today,
        "vertex_daily_cap": settings.vertex_daily_cap,
        "monthly_cost_inr": summary["total_cost_inr"],
        "chirp_remaining": summary["chirp_free_tier_remaining"],
        "chirp_limit": summary["chirp_free_tier_limit"],
        "total_commands": summary["total_interactions"],
        "timestamp": _utc_now_iso(),
    }


class HudEventBroadcaster:
    """Thread-safe publisher pushing live state, audio waveform, telemetry, and toast events."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._clients_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._current_state: HudState = "idle"
        self._current_detail: str = "Standing by"
        self._last_audio_emit: float = 0.0
        self.manual_trigger_event = threading.Event()
        self.stop_event = threading.Event()

    @property
    def current_state(self) -> HudState:
        with self._state_lock:
            return self._current_state

    @property
    def current_detail(self) -> str:
        with self._state_lock:
            return self._current_detail

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def register(self, ws: WebSocket) -> None:
        with self._clients_lock:
            self._clients.add(ws)

    def unregister(self, ws: WebSocket) -> None:
        with self._clients_lock:
            self._clients.discard(ws)

    def client_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    def state_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "type": "state",
                "state": self._current_state,
                "detail": self._current_detail,
                "timestamp": _utc_now_iso(),
            }

    async def _broadcast_async(self, payload: dict[str, Any]) -> None:
        message = json.dumps(payload)
        with self._clients_lock:
            clients = list(self._clients)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(message)
            except Exception:
                stale.append(ws)
        if stale:
            with self._clients_lock:
                for ws in stale:
                    self._clients.discard(ws)

    def _dispatch(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast_async(payload), loop)
        except Exception as exc:
            logger.debug("HUD broadcast skipped: %s", exc)

    def emit_state(self, state: HudState, detail: str = "") -> dict[str, Any]:
        """Update the current orb state and broadcast it to connected HUD clients."""
        if state not in HUD_STATES:
            raise ValueError(f"Invalid HUD state: {state!r}")
        with self._state_lock:
            self._current_state = state
            self._current_detail = detail
        payload = {
            "type": "state",
            "state": state,
            "detail": detail,
            "timestamp": _utc_now_iso(),
        }
        self._dispatch(payload)
        return payload

    def emit_audio_level(self, level: float, source: str = "mic") -> None:
        """Emit throttled (~20 Hz) normalized audio energy [0.0..1.0] for HUD waveform rings."""
        if self.client_count() == 0:
            return
        now = time.monotonic()
        if (now - self._last_audio_emit) < 0.048:
            return
        self._last_audio_emit = now
        clamped = max(0.0, min(1.0, float(level)))
        self._dispatch({
            "type": "audio_level",
            "level": round(clamped, 3),
            "source": source,
        })

    def emit_toast(
        self,
        *,
        status: str,
        title: str,
        message: str,
        transcript: str = "",
        route: str = "",
        cost_inr: float = 0.0,
        latency_ms: float = 0.0,
        duration_ms: int = 4500,
    ) -> dict[str, Any]:
        """Broadcast a non-focus-stealing HUD action readout event."""
        payload = {
            "type": "toast",
            "status": status,
            "title": title,
            "message": message,
            "transcript": transcript,
            "route": route,
            "cost_inr": round(float(cost_inr), 4),
            "latency_ms": round(float(latency_ms), 1),
            "duration_ms": int(duration_ms),
            "timestamp": _utc_now_iso(),
        }
        self._dispatch(payload)
        return payload

    def emit_telemetry(self, telemetry: dict[str, Any]) -> None:
        """Broadcast system telemetry snapshot to connected HUD clients."""
        if self.client_count() > 0:
            self._dispatch(telemetry)


def create_daemon_app(
    *,
    broadcaster: HudEventBroadcaster,
    repository: JarvisRepository,
    settings: Settings,
) -> FastAPI:
    """Create the local FastAPI + WebSocket app consumed by the Tauri HUD."""

    async def _telemetry_loop() -> None:
        # Prime psutil cpu_percent counter once
        psutil.cpu_percent(interval=None)
        while not broadcaster.stop_event.is_set():
            await asyncio.sleep(2.5)
            if broadcaster.client_count() > 0:
                try:
                    snapshot = collect_live_telemetry(repository, settings)
                    await broadcaster._broadcast_async(snapshot)
                except Exception as exc:
                    logger.debug("Telemetry broadcast error: %s", exc)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        broadcaster.attach_loop(asyncio.get_running_loop())
        task = asyncio.create_task(_telemetry_loop())
        try:
            yield
        finally:
            broadcaster.stop_event.set()
            task.cancel()

    app = FastAPI(title="Jarvis v1 Local HUD Daemon", version="1.0.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "state": broadcaster.current_state,
            "clients": broadcaster.client_count(),
        }

    @app.get("/cost-summary")
    async def cost_summary() -> dict[str, Any]:
        return repository.get_monthly_summary(
            chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month
        )

    @app.get("/telemetry")
    async def telemetry() -> dict[str, Any]:
        return collect_live_telemetry(repository, settings)

    @app.get("/recent")
    async def recent(limit: int = 6) -> list[dict[str, Any]]:
        return repository.list_recent_interactions(limit=limit)

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        broadcaster.register(websocket)
        try:
            await websocket.send_text(json.dumps(broadcaster.state_snapshot()))
            await websocket.send_text(
                json.dumps(collect_live_telemetry(repository, settings))
            )
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "trigger_listen":
                    broadcaster.manual_trigger_event.set()
                    await websocket.send_text(
                        json.dumps({"type": "ack", "action": "trigger_listen"})
                    )
                elif msg_type == "request_telemetry":
                    await websocket.send_text(
                        json.dumps(collect_live_telemetry(repository, settings))
                    )
                elif msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            pass
        finally:
            broadcaster.unregister(websocket)

    return app
