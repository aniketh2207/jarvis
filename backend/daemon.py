"""FastAPI + WebSocket daemon and thread-safe HUD event broadcaster for Jarvis v1."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Literal

import psutil
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from backend.config import Settings
from backend.db.repository import JarvisRepository
from backend.system_tools.timers import timer_snapshot

logger = logging.getLogger(__name__)

RECENT_ACTIONS_LIMIT = 5
HUD_NOTES_LIMIT = 5
STARTED_AT = time.monotonic()

HudState = Literal["idle", "listening", "thinking", "speaking", "error"]
HUD_STATES = frozenset({"idle", "listening", "thinking", "speaking", "error"})

ALLOWED_LOCAL_ORIGINS = frozenset({
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
    "http://127.0.0.1:1420",
    "http://localhost:1420",
    "http://127.0.0.1:8765",
    "http://localhost:8765",
})


def _is_allowed_ws_origin(
    origin: str | None,
    allowed_origins: set[str] | frozenset[str] = ALLOWED_LOCAL_ORIGINS,
) -> bool:
    """Allow local Tauri/Vite origins and origin-less non-browser clients; block rogue web tabs."""
    if not origin:
        return True
    return origin.strip().rstrip("/").lower() in allowed_origins


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _read_gpu_vram() -> dict[str, float | None]:
    """Read live NVIDIA GPU utilization and VRAM usage via nvidia-smi (non-fatal if absent)."""
    if shutil.which("nvidia-smi") is None:
        return {
            "gpu_percent": None,
            "vram_percent": None,
            "vram_used_gb": None,
            "vram_total_gb": None,
        }
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {
                "gpu_percent": None,
                "vram_percent": None,
                "vram_used_gb": None,
                "vram_total_gb": None,
            }
        first_line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) < 3:
            raise ValueError(f"Unexpected nvidia-smi output: {first_line!r}")
        gpu_pct = round(float(parts[0]), 1)
        used_mb = float(parts[1])
        total_mb = float(parts[2])
        vram_pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0
        return {
            "gpu_percent": gpu_pct,
            "vram_percent": vram_pct,
            "vram_used_gb": round(used_mb / 1024.0, 2),
            "vram_total_gb": round(total_mb / 1024.0, 1),
        }
    except Exception as exc:
        logger.debug("GPU VRAM telemetry unavailable: %s", exc)
        return {
            "gpu_percent": None,
            "vram_percent": None,
            "vram_used_gb": None,
            "vram_total_gb": None,
        }


def collect_live_telemetry(
    repository: JarvisRepository,
    settings: Settings,
    *,
    voice_alive: bool = False,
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

    summary, vertex_today = repository.get_telemetry_snapshot(
        chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month
    )
    gpu_stats = _read_gpu_vram()

    return {
        "type": "telemetry",
        "cpu_percent": cpu_pct,
        "ram_percent": ram_pct,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "gpu_percent": gpu_stats["gpu_percent"],
        "vram_percent": gpu_stats["vram_percent"],
        "vram_used_gb": gpu_stats["vram_used_gb"],
        "vram_total_gb": gpu_stats["vram_total_gb"],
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
        "web_today": repository.count_web_requests_today() if settings.web_answers else None,
        "web_daily_cap": settings.web_daily_cap,
        "reply_times": repository.get_reply_times(),
        "today": repository.get_today_summary(),
        "uptime_s": round(time.monotonic() - STARTED_AT),
        # What Jarvis is set up to do; the HUD works out the wording
        "abilities": {
            "voice": voice_alive,
            "ai": bool(settings.google_cloud_project),
            "web": settings.web_answers,
            "screen": settings.screen_questions,
            "alerts": settings.spoken_alerts,
        },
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
        self._voice_loop_alive: bool = False
        self._voice_loop_error: str | None = None
        self._recent_provider: Callable[[int], list[dict[str, Any]]] | None = None
        self._extras_provider: Callable[[], dict[str, Any]] | None = None
        self._last_audio_emit: float = 0.0
        self._private_use: str = ""
        self._watching = False
        self.manual_trigger_event = threading.Event()
        self.stop_event = threading.Event()

    @property
    def voice_loop_alive(self) -> bool:
        with self._state_lock:
            return self._voice_loop_alive

    @property
    def voice_loop_error(self) -> str | None:
        with self._state_lock:
            return self._voice_loop_error

    def set_voice_loop_alive(self, alive: bool, *, error: str | None = None) -> None:
        with self._state_lock:
            self._voice_loop_alive = alive
            if error is not None:
                self._voice_loop_error = error
            elif alive:
                self._voice_loop_error = None

    def set_recent_provider(self, provider: Callable[[int], list[dict[str, Any]]]) -> None:
        self._recent_provider = provider

    def set_extras_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        """Set the source of the tool actions and timers sent with recent interactions."""
        self._extras_provider = provider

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
                "private_use": self._shown_private_use(),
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

    def _shown_private_use(self) -> str:
        return self._private_use or ("watch" if self._watching else "")

    def emit_private_use(self, what: str) -> None:
        """Show that the screen or clipboard is being used; an empty string hides it again."""
        with self._state_lock:
            self._private_use = what
            shown = self._shown_private_use()
        self._dispatch({"type": "private_use", "what": shown})

    def emit_watching(self, watching: bool) -> None:
        """Keep the sign on for as long as Watch Mode runs, whatever else comes and goes."""
        with self._state_lock:
            self._watching = watching
            shown = self._shown_private_use()
        self._dispatch({"type": "private_use", "what": shown})

    def end_private_use(self) -> None:
        with self._state_lock:
            in_use = bool(self._private_use)
        if in_use:
            self.emit_private_use("")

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
        self.emit_recent(limit=3)
        return payload

    def emit_recent(self, limit: int = 3) -> None:
        """Push the latest interactions, tool actions and timers to connected HUD clients over WebSocket."""
        provider = self._recent_provider
        if provider is None or self.client_count() == 0:
            return
        try:
            items = provider(limit)
            extras = self._extras_provider() if self._extras_provider is not None else {}
            self._dispatch({"type": "recent", "items": items, **extras})
        except Exception as exc:
            logger.debug("Recent interactions broadcast skipped: %s", exc)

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

    def live_telemetry() -> dict[str, Any]:
        return collect_live_telemetry(
            repository, settings, voice_alive=broadcaster.voice_loop_alive
        )

    async def _telemetry_loop() -> None:
        # Prime psutil cpu_percent counter once
        psutil.cpu_percent(interval=None)
        while not broadcaster.stop_event.is_set():
            await asyncio.sleep(2.5)
            if broadcaster.client_count() > 0:
                try:
                    snapshot = live_telemetry()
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
    allowed_origins = set(ALLOWED_LOCAL_ORIGINS)
    allowed_origins.add(f"http://127.0.0.1:{settings.hud_ws_port}")
    allowed_origins.add(f"http://localhost:{settings.hud_ws_port}")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins),
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["*"],
    )
    broadcaster.set_recent_provider(
        lambda limit=3: repository.list_recent_interactions(limit=limit)
    )

    def hud_notes(kind: str) -> list[dict[str, Any]]:
        """Return the newest notes or open to-dos. They go only to the HUD on this PC."""
        rows = repository.list_notes(kind, newest_first=True, limit=HUD_NOTES_LIMIT)
        return [{key: row[key] for key in ("id", "text", "created_at")} for row in rows]

    def recent_extras() -> dict[str, Any]:
        return {
            "actions": repository.list_recent_tool_calls(limit=RECENT_ACTIONS_LIMIT),
            "timers": timer_snapshot(repository),
            "notes": hud_notes("note"),
            "todos": hud_notes("todo"),
            "open_todos": len(repository.list_notes("todo")),
        }

    broadcaster.set_extras_provider(recent_extras)

    def recent_message() -> str:
        return json.dumps({
            "type": "recent",
            "items": repository.list_recent_interactions(limit=3),
            **recent_extras(),
        })

    @app.get("/health")
    async def health() -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": "ok",
            "state": broadcaster.current_state,
            "clients": broadcaster.client_count(),
            "voice_loop_alive": broadcaster.voice_loop_alive,
        }
        if broadcaster.voice_loop_error:
            payload["voice_loop_error"] = broadcaster.voice_loop_error
        return payload

    @app.get("/cost-summary")
    async def cost_summary() -> dict[str, Any]:
        return repository.get_monthly_summary(
            chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month
        )

    @app.get("/telemetry")
    async def telemetry() -> dict[str, Any]:
        return live_telemetry()

    @app.get("/recent")
    async def recent(limit: int = 6) -> list[dict[str, Any]]:
        clamped_limit = max(1, min(50, limit))
        return repository.list_recent_interactions(limit=clamped_limit)

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if not _is_allowed_ws_origin(origin, allowed_origins):
            logger.warning("Rejected WebSocket connection from disallowed origin: %s", origin)
            await websocket.close(code=1008)
            return
        await websocket.accept()
        broadcaster.register(websocket)
        try:
            await websocket.send_text(json.dumps(broadcaster.state_snapshot()))
            await websocket.send_text(
                json.dumps(live_telemetry())
            )
            await websocket.send_text(recent_message())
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
                    if broadcaster.current_state == "idle":
                        broadcaster.manual_trigger_event.set()
                        await websocket.send_text(
                            json.dumps({"type": "ack", "action": "trigger_listen", "accepted": True})
                        )
                    else:
                        await websocket.send_text(
                            json.dumps({
                                "type": "ack",
                                "action": "trigger_listen",
                                "accepted": False,
                                "reason": "busy",
                                "state": broadcaster.current_state,
                            })
                        )
                elif msg_type == "request_telemetry":
                    await websocket.send_text(
                        json.dumps(live_telemetry())
                    )
                elif msg_type == "request_recent":
                    await websocket.send_text(recent_message())
                elif msg_type == "dismiss_timers":
                    repository.delete_answered_timers(include_missed=True)
                    await websocket.send_text(recent_message())
                elif msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            pass
        finally:
            broadcaster.unregister(websocket)

    return app
