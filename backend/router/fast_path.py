"""Deterministic zero-cost Local Fast-Path router (<50 ms) for single-intent commands."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from backend.db.repository import JarvisRepository
from backend.router.normalizer import is_compound_command, normalize_transcript
from backend.system_tools.apps import manage_app, resolve_app_spec
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.performance import get_performance_status
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace

_CONFIRM_WORDS = frozenset({
    "yes",
    "yeah",
    "yep",
    "yup",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "conform",  # common STT mishear of "confirm"
    "i confirm",
    "approved",
    "proceed",
    "do it",
    "go ahead",
    "yes do it",
    "yes confirm",
    "yes please",
    "lock it",
    "close it",
    "sure",
})

_REJECT_WORDS = frozenset({
    "no",
    "nope",
    "cancel",
    "abort",
    "never mind",
    "nevermind",
    "stop",
    "wait",
    "dont",
    "do not",
})

_CONFIRM_PREFIXES = ("confirm ", "conform ", "i confirm ", "yes confirm ", "yes i confirm ", "yes please ")
_NEGATION_TOKENS = frozenset({"no", "not", "dont", "cancel", "abort", "stop", "wait", "never", "nope"})


@dataclass(frozen=True)
class FastPathMatch:
    """Result from a deterministic Fast-Path execution."""

    tool_name: str
    result: dict[str, Any]
    latency_ms: float


class FastPathRouter:
    """Matches strict single-intent commands locally in Python (<50 ms, ₹0)."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        confirmation_gate: ConfirmationGate,
    ) -> None:
        self.repository = repository
        self.confirmation_gate = confirmation_gate

    def _execute_confirmed_pending(self, normalized: str) -> FastPathMatch | None:
        pending = self.confirmation_gate.get_active()
        if pending is None:
            return None

        t0 = time.perf_counter()
        words = set(normalized.split())
        has_negation = bool(words & _NEGATION_TOKENS)
        is_confirm = normalized in _CONFIRM_WORDS or (
            not has_negation
            and any(normalized.startswith(prefix) for prefix in _CONFIRM_PREFIXES)
        )
        if is_confirm:
            self.confirmation_gate.pop_active()
            if pending.tool_name == "media_focus":
                res = control_media_focus(
                    pending.kwargs["action"],
                    _python_confirmed=True,
                )
            elif pending.tool_name == "apps":
                res = manage_app(
                    pending.kwargs["operation"],
                    pending.kwargs["app_name"],
                    _python_confirmed=True,
                )
            else:
                res = make_result(
                    "error",
                    pending.action,
                    f"Unsupported pending confirmation tool '{pending.tool_name}'.",
                )
            return FastPathMatch(
                tool_name=pending.action,
                result=res,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if normalized in _REJECT_WORDS:
            self.confirmation_gate.pop_active()
            return FastPathMatch(
                tool_name="confirmation_cancelled",
                result=make_result(
                    "ok",
                    "confirmation_cancelled",
                    "Cancelled the pending action, sir.",
                    {"cancelled_action": pending.action},
                ),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        return None

    def route(self, raw_transcript: str) -> FastPathMatch | None:
        """Attempt deterministic local routing; return None to fall through to Vertex AI."""
        t0 = time.perf_counter()
        normalized = normalize_transcript(raw_transcript)
        if not normalized:
            return None

        # Check active confirmation gate first (strict yes/no/cancel)
        pending_res = self._execute_confirmed_pending(normalized)
        if pending_res is not None:
            return pending_res

        # Allow single-tool read-only performance metric pairs locally (₹0, <50 ms)
        if perf_pair := self._match_performance_pair(normalized):
            return FastPathMatch(
                tool_name="performance",
                result=perf_pair,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Compound commands ALWAYS fall through to Vertex AI
        if is_compound_command(normalized):
            return None

        match_result = self._match_single_intent(normalized)
        if match_result is None:
            return None

        tool_name, result = match_result
        # Register Python confirmation gate if tool requires explicit confirmation
        if result.get("status") == "needs_confirmation":
            action = str(result.get("action", tool_name))
            if action == "lock_screen":
                self.confirmation_gate.set_pending(
                    tool_name="media_focus",
                    action="lock_screen",
                    kwargs={"action": "lock_screen"},
                    prompt_message=result["message"],
                )
            elif action == "app_close":
                self.confirmation_gate.set_pending(
                    tool_name="apps",
                    action="app_close",
                    kwargs={
                        "operation": "close",
                        "app_name": str(result.get("data", {}).get("app", "")),
                    },
                    prompt_message=result["message"],
                )

        return FastPathMatch(
            tool_name=tool_name,
            result=result,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    @staticmethod
    def _match_performance_pair(text: str) -> dict[str, Any] | None:
        """Match combined two-metric read-only status queries locally without hitting Vertex AI."""
        m = re.fullmatch(
            r"(?:(?:whats|what is|check|get|show)\s+(?:the\s+)?)?"
            r"(battery|cpu|ram|memory)\s+(?:status\s+|usage\s+)?and\s+"
            r"(battery|cpu|ram|memory)(?:\s+(?:status|usage))?",
            text,
        )
        if not m:
            return None
        first = "ram" if m.group(1) == "memory" else m.group(1)
        second = "ram" if m.group(2) == "memory" else m.group(2)
        pair = frozenset({first, second})
        if pair == {"battery", "ram"}:
            return get_performance_status("battery_ram")
        if pair == {"cpu", "ram"}:
            return get_performance_status("cpu_ram")
        if pair == {"battery", "cpu"}:
            return get_performance_status("battery_cpu")
        return None

    def _match_single_intent(self, text: str) -> tuple[str, dict[str, Any]] | None:
        # 1. Volume
        if re.fullmatch(r"(?:mute|mute volume|mute audio|mute sound|silence audio)", text):
            return ("volume", control_volume("mute"))
        if re.fullmatch(r"(?:unmute|unmute volume|unmute audio|unmute sound)", text):
            return ("volume", control_volume("unmute"))
        if re.fullmatch(r"(?:whats|what is|check|get)?\s*(?:the\s+)?volume", text):
            return ("volume", control_volume("get"))
        if m := re.fullmatch(
            r"(?:(?:set|change|turn)\s+(?:the\s+)?volume(?:\s+to)?|volume(?:\s+to)?)\s+(\d+)",
            text,
        ):
            return ("volume", control_volume("set", level=int(m.group(1))))
        if m := re.fullmatch(
            r"(?:(?:increase|turn up|raise|up)\s+(?:the\s+)?volume|volume\s+up)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return ("volume", control_volume("increase", level=step))
        if m := re.fullmatch(
            r"(?:(?:decrease|turn down|lower|reduce|down)\s+(?:the\s+)?volume|volume\s+down)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return ("volume", control_volume("decrease", level=step))

        # 2. Brightness
        if re.fullmatch(r"(?:whats|what is|check|get)?\s*(?:the\s+)?(?:screen\s+)?brightness", text):
            return ("brightness", control_brightness("get"))
        if m := re.fullmatch(
            r"(?:(?:set|change|turn)\s+(?:the\s+)?(?:screen\s+)?brightness(?:\s+to)?|(?:screen\s+)?brightness(?:\s+to)?)\s+(\d+)",
            text,
        ):
            return ("brightness", control_brightness("set", level=int(m.group(1))))
        if m := re.fullmatch(
            r"(?:(?:increase|turn up|raise|brighten)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+up)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return ("brightness", control_brightness("increase", level=step))
        if m := re.fullmatch(
            r"(?:(?:decrease|turn down|lower|dim)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+down)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return ("brightness", control_brightness("decrease", level=step))
        if re.fullmatch(r"dim\s+(?:the\s+)?screen", text):
            return ("brightness", control_brightness("decrease", level=15))

        # 3. Media & Focus
        if re.fullmatch(r"(?:play|pause|play pause|resume|toggle playback|toggle media)", text):
            return ("media_focus", control_media_focus("play_pause"))
        if re.fullmatch(r"(?:next|next track|next song|skip|skip track|skip song)", text):
            return ("media_focus", control_media_focus("next_track"))
        if re.fullmatch(r"(?:previous|prev|previous track|previous song|last track|last song|go back)", text):
            return ("media_focus", control_media_focus("prev_track"))
        if re.fullmatch(r"(?:stop media|stop playback|stop music)", text):
            return ("media_focus", control_media_focus("stop_media"))
        if re.fullmatch(
            r"(?:(?:turn on|enable|toggle|turn off|disable)\s+)?(?:focus assist|do not disturb)",
            text,
        ):
            return ("media_focus", control_media_focus("focus_assist"))
        if re.fullmatch(
            r"(?:lock|lock screen|lock the screen|lock pc|lock the pc|lock computer|lock workstation)",
            text,
        ):
            return ("media_focus", control_media_focus("lock_screen", _python_confirmed=False))

        # 4. Workspaces
        if m := re.fullmatch(
            r"(?:open|launch)\s+(?:the\s+)?workspace\s+(.+?)(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            return ("workspace", open_workspace(m.group(1), self.repository))
        if m := re.fullmatch(
            r"(?:open|launch)\s+(?:the\s+)?(.+?)\s+workspace(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            return ("workspace", open_workspace(m.group(1), self.repository))

        # 5. Allowlisted Apps (strict allowlist check so non-apps route to Vertex AI)
        if m := re.fullmatch(
            r"(?:open|launch|start)\s+(?:the\s+)?(.+?)(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            app_candidate = m.group(1)
            if resolve_app_spec(app_candidate) is not None:
                return ("apps", manage_app("open", app_candidate))
            return None
        if m := re.fullmatch(r"(?:close|quit|exit)\s+(?:the\s+)?(.+)", text):
            app_candidate = m.group(1)
            if resolve_app_spec(app_candidate) is not None:
                return ("apps", manage_app("close", app_candidate, _python_confirmed=False))
            return None

        # 6. Performance
        if re.fullmatch(
            r"(?:system status|system performance|performance report|system check|run a system check|run a voice systems check|voice systems check|health check|pc status)",
            text,
        ):
            return ("performance", get_performance_status("summary"))
        if re.fullmatch(r"(?:cpu|cpu usage|check cpu|whats the cpu|what is the cpu|cpu status)", text):
            return ("performance", get_performance_status("cpu"))
        if re.fullmatch(
            r"(?:ram|memory|ram usage|memory usage|check ram|check memory|whats the ram|what is the ram|whats the memory)",
            text,
        ):
            return ("performance", get_performance_status("ram"))
        if re.fullmatch(r"(?:disk|disk space|disk usage|check disk|storage space)", text):
            return ("performance", get_performance_status("disk"))
        if re.fullmatch(r"(?:battery|battery status|battery level|check battery)", text):
            return ("performance", get_performance_status("battery"))
        if re.fullmatch(r"(?:top processes|running processes|heavy processes|process list)", text):
            return ("performance", get_performance_status("processes"))

        return None
