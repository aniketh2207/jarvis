"""FastAPI + WebSocket daemon and thread-safe HUD event broadcaster for Jarvis v1."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from backend.config import Settings
from backend.db.repository import JarvisRepository

logger = logging.getLogger(__name__)

HudState = Literal["idle", "listening", "thinking", "speaking", "error"]
HUD_STATES = frozenset({"idle", "listening", "thinking", "speaking", "error"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class HudEventBroadcaster:
    """Thread-safe publisher pushing live state and toast events to connected HUD WebSockets."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._clients_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._current_state: HudState = "idle"
        self._current_detail: str = "Standing by"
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

    def emit_toast(
        self,
        *,
        status: str,
        title: str,
        message: str,
        route: str = "",
        cost_inr: float = 0.0,
        latency_ms: float = 0.0,
        duration_ms: int = 3000,
    ) -> dict[str, Any]:
        """Broadcast a 3-second non-focus-stealing toast event to connected HUD clients."""
        payload = {
            "type": "toast",
            "status": status,
            "title": title,
            "message": message,
            "route": route,
            "cost_inr": round(float(cost_inr), 4),
            "latency_ms": round(float(latency_ms), 1),
            "duration_ms": int(duration_ms),
            "timestamp": _utc_now_iso(),
        }
        self._dispatch(payload)
        return payload


def create_daemon_app(
    *,
    broadcaster: HudEventBroadcaster,
    repository: JarvisRepository,
    settings: Settings,
) -> FastAPI:
    """Create the local FastAPI + WebSocket app consumed by the Tauri HUD."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        broadcaster.attach_loop(asyncio.get_running_loop())
        yield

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

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        broadcaster.register(websocket)
        try:
            await websocket.send_text(json.dumps(broadcaster.state_snapshot()))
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
                elif msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            pass
        finally:
            broadcaster.unregister(websocket)

    return app
