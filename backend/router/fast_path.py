"""Deterministic zero-cost Local Fast-Path router (<50 ms) for single-intent commands."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.db.repository import JarvisRepository
from backend.router.corrections import closest, correct_misheard
from backend.router.note_commands import parse_note_command
from backend.router.normalizer import is_compound_command, normalize_transcript
from backend.router.timer_commands import parse_several_timers, parse_timer_command
from backend.system_tools.apps import manage_app, resolve_app_spec
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate, PendingConfirmation, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.notes import notes_for_summary, run_note_command
from backend.system_tools.performance import get_performance_status
from backend.system_tools.risk import ToolRunner
from backend.system_tools.routines import (
    Routine,
    RoutineBook,
    RoutineStep,
    join_phrases,
    short_name,
)
from backend.system_tools.timers import run_timer_command, set_several
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace

CONFIRMATION_TIMEOUT_S = 8.0
ROUTINE_MATCH = 0.7
BARE_ROUTINE_MATCH = 0.85
_RUN_ROUTINE = re.compile(r"(?:run|start|begin|activate|launch|do)\s+(?:(?:my|the)\s+)?(.+)")

_CONFIRM_WORDS = frozenset({
    "yes",
    "yeah",
    "yep",
    "ok",
    "okay",
    "sure",
    "confirm",
    "do it",
    "go ahead",
    "close it",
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

_NEGATION_TOKENS = frozenset({"no", "not", "dont", "cancel", "abort", "stop", "wait", "never", "nope"})

_SHORT_APP_NAMES: dict[str, str] = {
    "vscode": "VS Code",
    "vs code": "VS Code",
    "visual studio code": "VS Code",
    "code": "VS Code",
    "cursor": "Cursor",
    "chrome": "Chrome",
    "google chrome": "Chrome",
    "edge": "Edge",
    "microsoft edge": "Edge",
    "ms edge": "Edge",
    "notepad": "Notepad",
    "calculator": "Calculator",
    "calc": "Calculator",
    "explorer": "File Explorer",
    "file explorer": "File Explorer",
    "terminal": "Windows Terminal",
    "windows terminal": "Windows Terminal",
    "task_manager": "Task Manager",
    "task manager": "Task Manager",
}


def format_confirmation_question(pending: PendingConfirmation) -> str:
    """Return a concise yes/no spoken question for a pending confirmation."""
    if pending.action == "app_close":
        raw_app = str(pending.kwargs.get("app_name", "")).strip().lower()
        label = _SHORT_APP_NAMES.get(raw_app, raw_app.replace("_", " ").title() or "the app")
        return f"Close {label}? Yes or no."
    if pending.action == "lock_screen":
        return "Lock the screen? Yes or no."
    msg = pending.prompt_message.strip()
    if msg.lower().endswith("yes or no."):
        return msg
    return f"{msg} Yes or no."


@dataclass(frozen=True)
class FastPathMatch:
    """Result from a deterministic Fast-Path execution."""

    tool_name: str
    result: dict[str, Any]
    latency_ms: float
    private: bool = False  # Keep the words out of the model's memory and the history


@dataclass(frozen=True)
class _PausedRoutine:
    """A routine waiting for a yes or no before its next step."""

    pending: PendingConfirmation
    routine: Routine
    step_index: int


class FastPathRouter:
    """Matches strict single-intent commands locally in Python (<50 ms, ₹0)."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        confirmation_gate: ConfirmationGate,
        notes_export_dir: Path | None = None,
        routines: RoutineBook | None = None,
    ) -> None:
        self.repository = repository
        self.confirmation_gate = confirmation_gate
        self.runner = ToolRunner(repository=repository, confirmation_gate=confirmation_gate)
        self.notes_export_dir = notes_export_dir
        self.routines = routines or RoutineBook()
        self._paused_routine: _PausedRoutine | None = None
        self._reprompted_pending: PendingConfirmation | None = None

    def cancel_pending(self, reason: str = "cancelled") -> PendingConfirmation | None:
        """Cancel any active pending confirmation and reset the unclear-reply counter."""
        pending = self.confirmation_gate.pop_active()
        self._reprompted_pending = None
        return pending

    def _drop_if_waiting(self, pending: PendingConfirmation) -> None:
        """Drop an old question, but keep a new one the latest command has just asked."""
        if self.confirmation_gate.get_active() is pending:
            self.confirmation_gate.pop_active()
        self._reprompted_pending = None

    def _paused_at(self, pending: PendingConfirmation) -> _PausedRoutine | None:
        """Return the routine this question belongs to, if any."""
        paused = self._paused_routine
        return paused if paused is not None and paused.pending is pending else None

    def _cancelled(self, pending: PendingConfirmation, reason: str) -> dict[str, Any]:
        message = "Cancelled, sir."
        paused = self._paused_at(pending)
        if paused is not None and paused.step_index + 1 < len(paused.routine.steps):
            message = f"Cancelled, sir, along with the rest of {paused.routine.name}."
        return make_result(
            "ok",
            "confirmation_cancelled",
            message,
            {"cancelled_action": pending.action, "reason": reason},
        )

    def _shorten_confirmation_prompt(self, result: dict[str, Any]) -> dict[str, Any]:
        """Replace a held action's message with the short yes/no question."""
        pending = self.confirmation_gate.get_active()
        if result.get("status") != "needs_confirmation" or pending is None:
            return result
        self._reprompted_pending = None
        return {**result, "message": format_confirmation_question(pending)}

    # Every local action goes through the runner, which applies the risk registry.
    def _volume(self, operation: str, level: int | None = None) -> tuple[str, dict[str, Any]]:
        return (
            "volume",
            self.runner.run("volume", operation, lambda: control_volume(operation, level=level)),
        )

    def _brightness(self, operation: str, level: int | None = None) -> tuple[str, dict[str, Any]]:
        return (
            "brightness",
            self.runner.run(
                "brightness", operation, lambda: control_brightness(operation, level=level)
            ),
        )

    def _media(self, action: str) -> tuple[str, dict[str, Any]]:
        return (
            "media_focus",
            self.runner.run(
                "media_focus",
                action,
                lambda: control_media_focus(action),
                pending_kwargs={"action": action},
            ),
        )

    def _performance(self, metric: str) -> tuple[str, dict[str, Any]]:
        return (
            "performance",
            self.runner.run("performance", metric, lambda: get_performance_status(metric)),
        )

    def _open_workspace(self, alias: str) -> tuple[str, dict[str, Any]]:
        return (
            "workspace",
            self.runner.run("workspace", "open", lambda: open_workspace(alias, self.repository)),
        )

    def _app(self, operation: str, app_name: str) -> tuple[str, dict[str, Any]] | None:
        """Open or close an allowlisted app; return None so other names go to Vertex AI."""
        spec = resolve_app_spec(app_name)
        if spec is None:
            return None
        return (
            "apps",
            self.runner.run(
                "apps",
                operation,
                lambda: manage_app(operation, app_name),
                target=spec.canonical,
                pending_action=f"app_{operation}",
                pending_kwargs={"operation": operation, "app_name": spec.canonical},
            ),
        )

    @staticmethod
    def _execute_pending(pending: PendingConfirmation) -> dict[str, Any]:
        """Carry out a confirmed action; tools not listed here are refused."""
        if pending.tool_name == "media_focus":
            return control_media_focus(pending.kwargs["action"], _python_confirmed=True)
        if pending.tool_name == "apps":
            return manage_app(
                pending.kwargs["operation"],
                pending.kwargs["app_name"],
                _python_confirmed=True,
            )
        return make_result(
            "error",
            pending.action,
            f"Unsupported pending confirmation tool '{pending.tool_name}'.",
        )

    def _handle_pending_confirmation(self, normalized: str) -> tuple[bool, FastPathMatch | None]:
        """Resolve a pending confirmation strictly on the immediately following reply.

        Returns `(handled, match)`. When `handled` is False and a pending confirmation
        existed, it has already been cancelled so the caller handles the new utterance
        normally without leaving the old confirmation alive.
        """
        pending = self.confirmation_gate.get_active()
        if pending is None:
            self._reprompted_pending = None
            return (False, None)

        if self._reprompted_pending is not None and self._reprompted_pending is not pending:
            self._reprompted_pending = None

        t0 = time.perf_counter()

        # 1. Explicit yes word (narrow allowlist; "close it" only applies to app_close)
        is_confirm = normalized in _CONFIRM_WORDS and (
            normalized != "close it" or pending.action == "app_close"
        )
        if is_confirm:
            self._reprompted_pending = None
            res = self.runner.run_confirmed(lambda: self._execute_pending(pending))
            if (paused := self._paused_at(pending)) is not None:
                res = self._run_routine(paused.routine, paused.step_index, confirmed=res)
            return (
                True,
                FastPathMatch(
                    tool_name=pending.action,
                    result=res,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                ),
            )

        # 2. Explicit no / cancel word
        if normalized in _REJECT_WORDS:
            self.confirmation_gate.pop_active()
            self._reprompted_pending = None
            return (
                True,
                FastPathMatch(
                    tool_name="confirmation_cancelled",
                    result=self._cancelled(pending, "rejected"),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                ),
            )

        # 3. Another recognised fast-path command cancels pending and executes that command
        if and_match := self._match_with_and(normalized):
            self._drop_if_waiting(pending)
            return (
                True,
                FastPathMatch(
                    tool_name=and_match[0],
                    result=and_match[1],
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                ),
            )

        if not is_compound_command(normalized):
            other_match = self._match_single_intent(normalized)
            if other_match is not None:
                self._drop_if_waiting(pending)
                tool_name, result = other_match
                result = self._shorten_confirmation_prompt(result)
                return (
                    True,
                    FastPathMatch(
                        tool_name=tool_name,
                        result=result,
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ),
                )

        # 4. Longer sentence (>= 3 words) cancels pending and is handled normally
        words = normalized.split()
        if len(words) >= 3:
            self.confirmation_gate.pop_active()
            self._reprompted_pending = None
            word_set = set(words)
            if (word_set & _NEGATION_TOKENS) and (
                "confirm" in word_set or "close" in word_set or "lock" in word_set
            ):
                return (
                    True,
                    FastPathMatch(
                        tool_name="confirmation_cancelled",
                        result=self._cancelled(pending, "rejected"),
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ),
                )
            return (False, None)

        # 5. Unclear 1-2 word reply: ask once more, then cancel
        if self._reprompted_pending is not pending:
            self._reprompted_pending = pending
            question = format_confirmation_question(pending)
            return (
                True,
                FastPathMatch(
                    tool_name="confirmation_reprompt",
                    result=make_result(
                        "needs_confirmation",
                        pending.action,
                        f"Sorry, I didn't catch that. {question}",
                        {
                            "requires_confirmation": True,
                            "reprompt": True,
                            "pending_action": pending.action,
                        },
                    ),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                ),
            )

        self.confirmation_gate.pop_active()
        self._reprompted_pending = None
        return (
            True,
            FastPathMatch(
                tool_name="confirmation_cancelled",
                result=self._cancelled(pending, "unclear_reply"),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            ),
        )

    def _match_notes(self, raw_transcript: str) -> FastPathMatch | None:
        """Handle notes locally; a summary of existing notes is left to the model."""
        t0 = time.perf_counter()
        command = parse_note_command(raw_transcript)
        if command is None:
            return None
        if command.action == "summarize":
            if notes_for_summary(self.repository):
                return None
            result = make_result("ok", "notes_summary", "You have no notes to summarize, sir.")
        else:
            result = self.runner.run(
                "notes",
                command.action,
                lambda: run_note_command(
                    self.repository, command, export_dir=self.notes_export_dir
                ),
            )
        return FastPathMatch(
            tool_name="notes",
            result=result,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            private=True,
        )

    def notes_to_summarize(self, raw_transcript: str) -> str | None:
        """Return the notes text only when the user asked for a summary of it."""
        command = parse_note_command(raw_transcript)
        if command is None or command.action != "summarize":
            return None
        text = notes_for_summary(self.repository)
        self.runner.run(
            "notes", "summarize", lambda: make_result("ok", "notes_summary", "Notes shared.")
        )
        return text or None

    def route(self, raw_transcript: str) -> FastPathMatch | None:
        """Attempt deterministic local routing; return None to fall through to Vertex AI."""
        t0 = time.perf_counter()
        normalized = normalize_transcript(raw_transcript)
        if not normalized:
            pending = self.confirmation_gate.get_active()
            if pending is not None:
                self.cancel_pending(reason="silence")
                return FastPathMatch(
                    tool_name="confirmation_cancelled",
                    result=self._cancelled(pending, "silence"),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )
            return None

        # Notes may contain any words, so they are matched first; one also drops a pending question
        if (note_match := self._match_notes(raw_transcript)) is not None:
            self.cancel_pending(reason="other_command")
            return note_match

        # Check active confirmation gate first (applies strictly to the direct reply)
        handled, pending_res = self._handle_pending_confirmation(normalized)
        if handled:
            return pending_res

        match_result = self._match_command(normalized)
        if match_result is None and (corrected := correct_misheard(normalized)):
            match_result = self._match_command(corrected)
        if match_result is None and (routine_result := self._match_misheard_routine(normalized)):
            match_result = ("routine", routine_result)
        if match_result is None:
            return None

        tool_name, result = match_result
        if tool_name != "routine":  # A routine words its own question
            result = self._shorten_confirmation_prompt(result)

        return FastPathMatch(
            tool_name=tool_name,
            result=result,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _match_command(self, text: str) -> tuple[str, dict[str, Any]] | None:
        """Match one command; compound ones not known here always go to Vertex AI."""
        # Single commands that may contain "and" are matched before the compound check
        if and_match := self._match_with_and(text):
            return and_match
        return None if is_compound_command(text) else self._match_single_intent(text)

    def _match_with_and(self, text: str) -> tuple[str, dict[str, Any]] | None:
        """Match timers ("1 hour and 30 minutes"), routine names and "battery and ram" checks."""
        if routine_result := self._match_routine(text):
            return ("routine", routine_result)
        if command := parse_timer_command(text):
            return (
                "timers",
                self.runner.run(
                    "timers", command.action, lambda: run_timer_command(self.repository, command)
                ),
            )
        if several := parse_several_timers(text):
            return (
                "timers",
                self.runner.run("timers", "set", lambda: set_several(self.repository, several)),
            )
        if perf_pair := self._match_performance_pair(text):
            return ("performance", perf_pair)
        return None

    def _match_routine(self, text: str) -> dict[str, Any] | None:
        """Handle "run study mode", "start my study routine" and "list my routines"."""
        if re.fullmatch(
            r"(?:(?:list|show|whats|what are)\s+)?(?:me\s+)?(?:my|the)\s+routines"
            r"|(?:list|show)\s+routines|(?:what|which) routines do i have",
            text,
        ):
            names = [routine.name for routine in self.routines.routines.values()]
            if not names:
                return self._no_routine("You have no routines yet, sir.")
            return make_result("ok", "routine_list", f"Your routines: {join_phrases(names)}.")

        m = _RUN_ROUTINE.fullmatch(text)
        if m is None:
            return None
        spoken = m.group(1)
        routine = self.routines.routines.get(short_name(spoken))
        if routine is not None and (
            spoken.endswith((" mode", " routine")) or spoken == normalize_transcript(routine.name)
        ):
            return self._run_routine(routine)
        return None

    def _match_misheard_routine(self, text: str) -> dict[str, Any] | None:
        """Handle "run steady mode" for study mode, or a name whose "run" was not heard."""
        routines = self.routines.routines
        m = _RUN_ROUTINE.fullmatch(text)
        if m is None:
            routine = routines.get(short_name(text))
            is_full_name = routine is not None and text == normalize_transcript(routine.name)
            return self._run_routine(routine) if routine and is_full_name else None

        spoken = m.group(1)
        if is_compound_command(spoken):
            return None
        name = re.sub(r" (?:mode|mood|mod|more|routine)$", "", spoken)
        # Without "mode" or "routine" it may be something else, so it must be closer
        cutoff = ROUTINE_MATCH if name != spoken else BARE_ROUTINE_MATCH
        if key := closest(name, routines, cutoff):
            return self._run_routine(routines[key])
        if spoken.endswith(" routine"):
            return self._no_routine(f"I don't have a {spoken}, sir.")
        return None

    def _no_routine(self, message: str) -> dict[str, Any]:
        if self.routines.errors:
            message += " The routines file has mistakes, which are listed when Jarvis starts."
        return make_result("error", "routine", message, {"errors": list(self.routines.errors)})

    def _run_routine(
        self, routine: Routine, start: int = 0, *, confirmed: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run steps in order, pausing at one that needs a yes.

        `confirmed` is the result of the step at `start` when the user has just approved it.
        """
        phrases: list[str] = []
        results: list[dict[str, Any]] = []
        for index, step in enumerate(routine.steps[start:], start):
            is_confirmed_step = confirmed is not None and index == start
            result = confirmed if is_confirmed_step else self._run_step(step)
            assert result is not None
            pending = self.confirmation_gate.get_active()
            if result["status"] == "needs_confirmation" and pending is not None:
                self._paused_routine = _PausedRoutine(pending, routine, index)
                self._reprompted_pending = None
                question = format_confirmation_question(pending)
                so_far = f"{routine.name}: {join_phrases(phrases)}. " if phrases else ""
                message = so_far[:1].upper() + so_far[1:] + question
                return {**result, "message": message, "data": {**result["data"], "steps": results}}
            phrases.append(step.describe(ok=result["status"] == "ok"))
            results.append(result)
        self._paused_routine = None
        status = "ok" if all(r["status"] == "ok" for r in results) else "error"
        message = f"{routine.name[:1].upper()}{routine.name[1:]}: {join_phrases(phrases)}."
        return make_result(status, "routine", message, {"steps": results})

    def _run_step(self, step: RoutineStep) -> dict[str, Any]:
        """Run one step through the same checked methods as a spoken command."""
        if step.tool == "volume":
            return self._volume(step.action, step.level)[1]
        if step.tool == "brightness":
            return self._brightness(step.action, step.level)[1]
        if step.tool == "media_focus":
            return self._media(step.action)[1]
        if step.tool == "workspace":
            return self._open_workspace(str(step.target))[1]
        match = self._app(step.action, str(step.target))
        return match[1] if match else self.runner.refuse(f"Unknown app '{step.target}'.")

    def _match_performance_pair(self, text: str) -> dict[str, Any] | None:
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
            return self._performance("battery_ram")[1]
        if pair == {"cpu", "ram"}:
            return self._performance("cpu_ram")[1]
        if pair == {"battery", "cpu"}:
            return self._performance("battery_cpu")[1]
        return None

    def _match_single_intent(self, text: str) -> tuple[str, dict[str, Any]] | None:
        # 1. Volume
        if re.fullmatch(r"(?:mute|mute volume|mute audio|mute sound|silence audio)", text):
            return self._volume("mute")
        if re.fullmatch(r"(?:unmute|unmute volume|unmute audio|unmute sound)", text):
            return self._volume("unmute")
        if re.fullmatch(r"(?:whats|what is|check|get)?\s*(?:the\s+)?volume", text):
            return self._volume("get")
        if m := re.fullmatch(
            r"(?:(?:set|change|turn)\s+(?:the\s+)?volume(?:\s+to)?|volume(?:\s+to)?)\s+(\d+)",
            text,
        ):
            return self._volume("set", level=int(m.group(1)))
        if m := re.fullmatch(
            r"(?:(?:increase|turn up|raise|up)\s+(?:the\s+)?volume|volume\s+up)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return self._volume("increase", level=step)
        if m := re.fullmatch(
            r"(?:(?:decrease|turn down|lower|reduce|down)\s+(?:the\s+)?volume|volume\s+down)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return self._volume("decrease", level=step)

        # 2. Brightness
        if re.fullmatch(r"(?:whats|what is|check|get)?\s*(?:the\s+)?(?:screen\s+)?brightness", text):
            return self._brightness("get")
        if m := re.fullmatch(
            r"(?:(?:set|change|turn)\s+(?:the\s+)?(?:screen\s+)?brightness(?:\s+to)?|(?:screen\s+)?brightness(?:\s+to)?)\s+(\d+)",
            text,
        ):
            return self._brightness("set", level=int(m.group(1)))
        if m := re.fullmatch(
            r"(?:(?:increase|turn up|raise|brighten)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+up)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return self._brightness("increase", level=step)
        if m := re.fullmatch(
            r"(?:(?:decrease|turn down|lower|dim)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+down)(?:\s+(?:by\s+)?(\d+))?",
            text,
        ):
            step = int(m.group(1)) if m.group(1) else 10
            return self._brightness("decrease", level=step)
        if re.fullmatch(r"dim\s+(?:the\s+)?screen", text):
            return self._brightness("decrease", level=15)

        # 3. Media & Focus
        if re.fullmatch(r"(?:play|resume)", text):
            return self._media("play")
        if re.fullmatch(r"pause", text):
            return self._media("pause")
        if re.fullmatch(r"(?:play pause|toggle playback|toggle media)", text):
            return self._media("play_pause")
        if re.fullmatch(r"(?:next|next track|next song|skip|skip track|skip song)", text):
            return self._media("next_track")
        if re.fullmatch(r"(?:previous|prev|previous track|previous song|last track|last song|go back)", text):
            return self._media("prev_track")
        if re.fullmatch(r"(?:stop media|stop playback|stop music)", text):
            return self._media("stop_media")
        if re.fullmatch(
            r"(?:(?:turn on|enable|toggle|turn off|disable)\s+)?(?:focus assist|do not disturb)",
            text,
        ):
            return self._media("focus_assist")
        if re.fullmatch(
            r"(?:lock|lock screen|lock the screen|lock pc|lock the pc|lock computer|lock workstation)",
            text,
        ):
            return self._media("lock_screen")

        # 4. Workspaces
        if m := re.fullmatch(
            r"(?:open|launch)\s+(?:the\s+)?workspace\s+(.+?)(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            return self._open_workspace(m.group(1))
        if m := re.fullmatch(
            r"(?:open|launch)\s+(?:the\s+)?(.+?)\s+workspace(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            return self._open_workspace(m.group(1))

        # 5. Allowlisted Apps (strict allowlist check so non-apps route to Vertex AI)
        if m := re.fullmatch(
            r"(?:open|launch|start)\s+(?:the\s+)?(.+?)(?:\s+in\s+(?:the\s+)?background)?",
            text,
        ):
            return self._app("open", m.group(1))
        if m := re.fullmatch(r"(?:close|quit|exit)\s+(?:the\s+)?(.+)", text):
            return self._app("close", m.group(1))

        # 6. Performance
        if re.fullmatch(
            r"(?:system status|system performance|performance report|system check|run a system check|run a voice systems check|voice systems check|health check|pc status)",
            text,
        ):
            return self._performance("summary")
        if re.fullmatch(r"(?:cpu|cpu usage|check cpu|whats the cpu|what is the cpu|cpu status)", text):
            return self._performance("cpu")
        if re.fullmatch(
            r"(?:ram|memory|ram usage|memory usage|check ram|check memory|whats the ram|what is the ram|whats the memory)",
            text,
        ):
            return self._performance("ram")
        if re.fullmatch(r"(?:disk|disk space|disk usage|check disk|storage space)", text):
            return self._performance("disk")
        if re.fullmatch(r"(?:battery|battery status|battery level|check battery)", text):
            return self._performance("battery")
        if re.fullmatch(r"(?:top processes|running processes|heavy processes|process list)", text):
            return self._performance("processes")

        return None
