"""Deterministic zero-cost Local Fast-Path router (<50 ms) for single-intent commands."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from backend.brain.private_context import (
    CLIPBOARD_REWRITE_INSTRUCTION,
    CLIPBOARD_SUMMARY_INSTRUCTION,
    NOTES_INSTRUCTION,
    NOTHING_TO_COPY,
    SCREEN_COPY_INSTRUCTION,
    SCREEN_INSTRUCTION,
    PrivateContext,
)
from backend.db.repository import JarvisRepository
from backend.router.answers import NEVER_MIND, answer_question
from backend.router.chrome_commands import ChromeCommand, closest_profile, parse_chrome_command
from backend.router.clipboard_commands import ClipboardAction, parse_clipboard_command
from backend.router.corrections import closest, correct_misheard
from backend.router.location_commands import LocationCommand, parse_location_command
from backend.router.note_commands import parse_note_command
from backend.router.normalizer import is_compound_command, normalize_transcript
from backend.router.screen_questions import (
    is_screen_follow_up,
    parse_screen_copy,
    parse_screen_question,
)
from backend.router.timer_commands import parse_several_timers, parse_timer_command
from backend.router.watch_commands import (
    WatchCommand,
    answer_watch_question,
    parse_watch_control,
    parse_watch_start,
)
from backend.router.web_questions import asks_about_here, needs_web
from backend.system_tools.apps import manage_app, resolve_app_spec
from backend.system_tools.brightness import control_brightness
from backend.system_tools.chrome import (
    DEFAULT_PROFILE,
    NEW_TAB_URL,
    SITES,
    default_profile,
    open_chrome,
    open_default_profile,
    search_url,
)
from backend.system_tools.clipboard import (
    PrivateClipboardError,
    clipboard_version,
    looks_secret,
    read_clipboard,
    write_clipboard,
)
from backend.system_tools.contracts import ConfirmationGate, PendingConfirmation, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.notes import (
    NoteCommand,
    NoteMemory,
    choose_to_delete,
    delete_notes,
    notes_for_summary,
    run_note_command,
)
from backend.system_tools.performance import get_performance_status
from backend.system_tools.questions import Question, ask, take_question
from backend.system_tools.risk import ToolRunner
from backend.system_tools.routines import (
    Routine,
    RoutineBook,
    RoutineStep,
    join_phrases,
    short_name,
)
from backend.system_tools.screen import KeptPicture, PictureMemory, ScreenArea, capture_png
from backend.system_tools.timers import TimerCommand, run_timer_command, set_several
from backend.system_tools.volume import control_volume
from backend.system_tools.watch import WATCH_MINUTES, ScreenWatch
from backend.system_tools.window_picture import active_window
from backend.system_tools.workspace import open_workspace

CONFIRMATION_TIMEOUT_S = 8.0
_PRIVATE_ACTIONS = frozenset({"chrome_search"})  # The model must not see these words later
QUESTION_TTL_S = 30.0
_QUESTION_TOOLS = {
    "which_timer": "timers", "timer_length": "timers",
    "note_text": "notes", "which_todo": "notes",
    "watch_for": "watch",
}
WEB_FOLLOW_UP_S = 45.0
CLIPBOARD_SPOKEN_CHARS = 600  # About 40 seconds of speech
CLIPBOARD_SENT_CHARS = 8000
CLIPBOARD_REWRITE_CHARS = 4000
ROUTINE_MATCH = 0.7
BARE_ROUTINE_MATCH = 0.85
_STOP_ROUTINE = re.compile(
    r"(?:(?:switch|turn) off?|stop|end|exit|quit|leave|deactivate|disable|cancel|close)"
    r" (?:(?:my|the) )?(.+)|(?:switch|turn) (?:(?:my|the) )?(.+) off"
)
_MEDIA = r"(?: (?:the |my )?(?:media|music|songs?|video|playback))?"
_PLAY = re.compile(rf"(?:play|resume|unpause){_MEDIA}|(?:continue|keep) playing{_MEDIA}")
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

_YES_AND = re.compile(r"^(?:yes|yeah|yep|sure) (?=(?:yes|do it|go ahead)$)")  # "Yes, go ahead"

_CONFIRM_DELETE_WORDS = frozenset({"delete it", "delete them", "remove it", "remove them"})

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


@dataclass(frozen=True)
class _OpenQuestion:
    question: Question
    message: str
    private: bool
    asked_at: float
    asked_again: bool = False


class FastPathRouter:
    """Matches strict single-intent commands locally in Python (<50 ms, ₹0)."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        confirmation_gate: ConfirmationGate,
        notes_export_dir: Path | None = None,
        routines: RoutineBook | None = None,
        web_daily_cap: int | None = None,
        screen_questions: bool = True,
    ) -> None:
        """`web_daily_cap` is None when answers from the web are switched off."""
        self.repository = repository
        self.confirmation_gate = confirmation_gate
        self.runner = ToolRunner(repository=repository, confirmation_gate=confirmation_gate)
        self.notes_export_dir = notes_export_dir
        self.routines = routines or RoutineBook()
        self.web_daily_cap = web_daily_cap
        self._last_web_question: float | None = None
        self._play_requested = False
        self._note_memory = NoteMemory()
        self.screen_questions = screen_questions
        self._may_look_at_screen = False  # Asked once each time Jarvis is started
        self._picture = PictureMemory()
        self.watch: ScreenWatch | None = None  # Set once there is a model to look for things
        self._screen_is_topic = False  # Set when a question is about the picture ...
        self._screen_was_topic = False  # ... and this says the one before was
        self._private: PrivateContext | None = None
        self._clipboard_before: str | None = None  # What the last rewrite or copy replaced
        # Told what is being taken from the PC, so the HUD can show it
        self.on_private_use: Callable[[str], None] = lambda _what: None
        self._paused_routine: _PausedRoutine | None = None
        self._before_routine: dict[str, dict[str, dict[str, Any]]] = {}
        self._open_question: _OpenQuestion | None = None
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

    def take_play_request(self) -> bool:
        """Return True once after "play the media" worked, because it starts on standby."""
        requested, self._play_requested = self._play_requested, False
        return requested

    def _location(self, command: LocationCommand) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            if command.action == "set":
                self.repository.set_preference("location", command.place)
                message = f"{command.place} it is, sir. I'll use that when you don't name a place."
            elif command.action == "forget":
                self.repository.set_preference("location", None)
                message = "Forgotten, sir."
            elif place := self.repository.get_preference("location"):
                message = f"Your saved location is {place}, sir."
            else:
                message = "You haven't told me, sir. Say 'my location is', and then your city."
            return make_result("ok", f"location_{command.action}", message)

        return self.runner.run("location", command.action, _run)

    def place_for(self, raw_transcript: str) -> str | None:
        """Return the saved location, but only for a question about where the user is."""
        if not asks_about_here(normalize_transcript(raw_transcript)):
            return None
        return self.repository.get_preference("location")

    def _ask_for_place(self, normalized: str) -> dict[str, Any] | None:
        """Ask where the user is, because a web search would guess."""
        if not self._needs_web(normalized) or not asks_about_here(normalized):
            return None
        if self.repository.get_preference("location"):
            return None
        self._last_web_question = time.monotonic()  # So that just a city answers it
        message = "Which place, sir? To save one, say 'my location is', and then your city."
        return make_result("ok", "location_ask", message)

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
                lambda: open_default_profile(operation, spec.canonical, self.repository)
                or manage_app(operation, app_name),
                target=spec.canonical,
                pending_action=f"app_{operation}",
                pending_kwargs={"operation": operation, "app_name": spec.canonical},
            ),
        )

    def _chrome(self, command: ChromeCommand) -> tuple[str, dict[str, Any]]:
        """Open something in Chrome, or read or change the default profile."""
        nicknames = list(self.repository.list_chrome_profiles())
        profile = default_profile(self.repository)
        if command.profile is not None:
            profile = closest_profile(command.profile, nicknames)
            # A guess is fine for opening a window, but a saved default needs the exact name
            if profile is None or (command.action == "set_default" and profile != command.profile):
                return ("chrome", self._unknown_profile(command, nicknames))

        def _run() -> dict[str, Any]:
            if command.action == "set_default":
                self.repository.set_preference(DEFAULT_PROFILE, profile)
                message = f"I'll use your {profile} profile from now on, sir."
            elif command.action == "forget_default":
                self.repository.set_preference(DEFAULT_PROFILE, None)
                message = "Forgotten, sir. Chrome will choose the profile."
            elif command.action == "read_profiles":
                message = self._describe_profiles(nicknames, profile)
            elif command.action == "open_site":
                url = SITES[str(command.site)][0]
                return open_chrome(
                    self.repository, "open_site", str(command.site), profile=profile, url=url
                )
            elif command.action == "search":
                url, what = search_url(command.query, command.place), f"your {command.place} search"
                return open_chrome(self.repository, "search", what, profile=profile, url=url)
            elif command.action == "new_tab":
                return open_chrome(
                    self.repository, "new_tab", "a new tab", profile=profile, url=NEW_TAB_URL
                )
            else:
                return open_chrome(self.repository, "open", "Chrome", profile=profile)
            return make_result("ok", f"chrome_{command.action}", message)

        if command.action == "close_profile":
            message = "I can only close all of Chrome, sir. Say 'close Chrome' if you want that."
            return ("chrome", make_result("unsupported", "chrome_close_profile", message))
        if command.action == "open_site" and command.site is None:
            message = "That site isn't on my list, sir. Say 'search Chrome for', and its name."
            return ("chrome", make_result("unsupported", "chrome_open_site", message))
        return ("chrome", self.runner.run("chrome", command.action, _run))

    def _unknown_profile(self, command: ChromeCommand, nicknames: list[str]) -> dict[str, Any]:
        if re.search(r"\b(?:incognito|private|guest)\b", str(command.profile)):
            message = "I can't open incognito or guest windows yet, sir."
        elif nicknames:
            message = f"I don't know that profile, sir. I know {join_phrases(nicknames)}."
        else:
            message = "I don't know your Chrome profiles yet, sir. The setup command adds them."
        return make_result("unsupported", f"chrome_{command.action}", message)

    @staticmethod
    def _describe_profiles(nicknames: list[str], default: str | None) -> str:
        if not nicknames:
            return "I don't know your Chrome profiles yet, sir. The setup command adds them."
        usual = f"I use {default} unless you name another." if default else "None is the default."
        return f"Your profiles are {join_phrases(nicknames)}, sir. {usual}"

    def _look_at_screen(
        self,
        area: ScreenArea,
        question: str,
        *,
        to_copy: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        """Take a picture for the model, asking first the first time."""
        if not self.screen_questions:
            message = "Looking at the screen is switched off, sir."
            return ("screen", make_result("unsupported", "screen_capture", message))
        return (
            "screen",
            self.runner.run(
                "screen",
                "copy" if to_copy else "capture",
                lambda: self._capture_screen(area, question, to_copy=to_copy),
                pending_kwargs={"area": area, "question": question, "to_copy": to_copy},
                prompt="That sends a picture of your screen to Google, sir. Go ahead?",
                always_ask=not self._may_look_at_screen,
            ),
        )

    def _capture_screen(
        self, area: ScreenArea, question: str, *, to_copy: bool = False
    ) -> dict[str, Any]:
        self.on_private_use("screen")
        self._picture.forget()
        try:
            picture = capture_png(area)
        except OSError as exc:
            self.on_private_use("")
            return make_result(
                "error", "screen_capture", "I couldn't take a picture of the screen, sir.",
                {"reason": str(exc)},
            )
        self._picture.keep(picture, question)
        return self._ask_about_picture(picture, question, to_copy=to_copy)

    def _ask_about_picture(self, png: bytes, question: str, *, to_copy: bool) -> dict[str, Any]:
        """Hand the picture to the model, to answer or to put its text on the clipboard."""
        self._screen_is_topic = True
        if not to_copy:
            self._private = PrivateContext(
                "screen", SCREEN_INSTRUCTION, question=question, image_png=png
            )
            return make_result("ok", "screen_capture", "Looking at the screen, sir.")
        try:
            version = clipboard_version()
        except OSError:
            return make_result("error", "screen_copy", "I couldn't open the clipboard, sir.")
        self._private = PrivateContext(
            "screen",
            SCREEN_COPY_INSTRUCTION,
            question=question,
            image_png=png,
            max_output_tokens=4096,
            temperature=0.0,
            finish=lambda text: self._copy_from_picture(text, version),
        )
        return make_result("ok", "screen_copy", "Copying, sir.")

    def _match_screen(self, normalized: str, request: str) -> tuple[str, dict[str, Any]] | None:
        """Handle a question about the screen, a follow-up about its picture, or "copy that"."""
        if command := parse_watch_start(request):
            return ("watch", self._start_watching(command))
        kept = self._picture.get() if self.screen_questions else None
        is_topic = self._screen_was_topic and kept is not None
        copy = parse_screen_copy(normalized, is_topic=is_topic)
        follows_up = copy == "same" or (
            copy is None
            and not needs_web(normalized)
            and is_screen_follow_up(normalized, is_topic=is_topic)
        )
        if kept is not None and follows_up:
            return self._reuse_picture(kept, request, to_copy=copy is not None)
        if copy is not None:
            area = "window" if copy == "same" else copy
            return self._look_at_screen(area, request, to_copy=True)
        if area := parse_screen_question(normalized):
            return self._look_at_screen(area, request)
        return None

    def _start_watching(self, command: WatchCommand) -> dict[str, Any]:
        """Ask for permission to watch the window in front, which is needed every time."""
        watch = self.watch
        if watch is None or not self.screen_questions:
            message = "Looking at the screen is switched off, sir."
            return make_result("unsupported", "watch_start", message)
        if not command.what:
            question = Question("watch_for", command)
            return ask("watch_start", "What should I look for, sir?", question)
        if watch.pictures_left() <= 0:
            message = "Today's limit for watching is used up, sir."
            return make_result("unsupported", "watch_start", message)
        try:
            window = active_window()
        except OSError:
            window = None
        if window is None:
            message = "Click the window you want me to watch first, sir, then ask again."
            return make_result("error", "watch_start", message)
        name = f"this {window.app} window" if window.app else "this window"
        return self.runner.run(
            "watch",
            "start",
            lambda: make_result("error", "watch_start", "That needs your permission, sir."),
            pending_kwargs={"window": window, "what": command.what, "request": command.request},
            prompt=(
                f"I'll watch {name} for '{command.what}', and send pictures of it to Google when "
                "it changes. Go ahead?"
            ),
            always_ask=True,
        )

    def _control_watch(self, command: WatchCommand) -> tuple[str, dict[str, Any]]:
        def _run() -> dict[str, Any]:
            watch = self.watch
            if command.action == "stop":
                stopped = watch is not None and watch.stop()
                message = "I've stopped watching, sir." if stopped else "I wasn't watching, sir."
            else:
                message = (watch and watch.describe()) or "I'm not watching anything, sir."
            # It ended by itself while the user was talking, and nobody has said so yet
            if watch is not None and not watch.is_running and (result := watch.take_result()):
                message = f"{message} {result}" if message.startswith("I've") else result
            return make_result("ok", f"watch_{command.action}", message)

        return ("watch", self.runner.run("watch", command.action, _run))

    def _reuse_picture(
        self, kept: KeptPicture, request: str, *, to_copy: bool
    ) -> tuple[str, dict[str, Any]]:
        def _run() -> dict[str, Any]:
            self.on_private_use("screen")
            question = f'{request} (Earlier I asked: "{kept.question}")'
            return self._ask_about_picture(kept.png, question, to_copy=to_copy)

        return ("screen", self.runner.run("screen", "copy" if to_copy else "follow_up", _run))

    def _copy_from_picture(self, text: str, version: int) -> dict[str, Any]:
        """Put the text the model read on the clipboard, unless something else was copied."""
        text = re.sub(r"\A```\w*\n(.*?)\n?```\Z", r"\1", text.strip(), flags=re.S)
        if not text or NOTHING_TO_COPY in text:
            message = "I couldn't find that in the picture, sir, so your clipboard is unchanged."
            return make_result("error", "screen_copy", message)
        if looks_secret(text, guess=False):  # It stays on this PC, and errors hold odd codes
            message = "That may hold a password, key or card number, sir, so I didn't copy it."
            return make_result("unsupported", "screen_copy", message)
        try:
            if clipboard_version() != version:
                message = "You copied something else in the meantime, sir, so I left it alone."
                return make_result("error", "screen_copy", message)
            try:
                before = read_clipboard()
            except PrivateClipboardError:
                before = ""
            write_clipboard(text)
        except OSError:
            return make_result("error", "screen_copy", "I couldn't update the clipboard, sir.")
        # An older text must not come back later, so this is cleared when nothing can be kept
        self._clipboard_before = before if before.strip() and not looks_secret(before) else None
        message = "Copied, sir. I read it from a picture, so check it before you rely on it."
        if self._clipboard_before is not None:
            message += " Say 'restore my clipboard' to undo it."
        return make_result("ok", "screen_copy", message)

    def _clipboard(self, action: ClipboardAction, request: str) -> tuple[str, dict[str, Any]]:
        def _run() -> dict[str, Any]:
            return self._restore_clipboard() if action == "restore" else self._use_clipboard(
                action, request
            )

        return ("clipboard", self.runner.run("clipboard", action, _run))

    def _use_clipboard(self, action: ClipboardAction, request: str) -> dict[str, Any]:
        """Read the clipboard aloud, or prepare it for the model."""
        name = f"clipboard_{action}"
        try:
            text = read_clipboard().strip()
        except PrivateClipboardError:
            text, secret = "", True
        except OSError:
            return make_result("error", name, "I couldn't open the clipboard, sir.")
        else:
            secret = looks_secret(text)
        if secret:
            message = (
                "That looks like a password, key or card number, sir, so I won't read it out or "
                "send it anywhere."
            )
            return make_result("unsupported", name, message)
        if not text:
            return make_result("ok", name, "There is no text on your clipboard, sir.")

        if action == "read":
            self.on_private_use("clipboard")  # Google turns the words into speech
            if len(text) > CLIPBOARD_SPOKEN_CHARS:
                text = f"{text[:CLIPBOARD_SPOKEN_CHARS]}... and it goes on, sir."
            return make_result("ok", name, text)
        if action == "rewrite" and len(text) > CLIPBOARD_REWRITE_CHARS:
            message = f"That is too long to rewrite, sir. I can do {CLIPBOARD_REWRITE_CHARS} characters."
            return make_result("unsupported", name, message)

        self.on_private_use("clipboard")
        if action == "rewrite":
            self._private = PrivateContext(
                "clipboard",
                CLIPBOARD_REWRITE_INSTRUCTION,
                question=request,
                text=text,
                max_output_tokens=4096,
                finish=lambda new_text: self._replace_clipboard(text, new_text),
            )
        else:
            if len(text) > CLIPBOARD_SENT_CHARS:
                request += " (Only the first part is included. Say so.)"
            self._private = PrivateContext(
                "clipboard",
                CLIPBOARD_SUMMARY_INSTRUCTION,
                question=request,
                text=text[:CLIPBOARD_SENT_CHARS],
            )
        return make_result("ok", name, "Sent to the model.")

    def _replace_clipboard(self, original: str, new_text: str) -> dict[str, Any]:
        try:
            if read_clipboard().strip() != original:
                message = "Your clipboard changed in the meantime, sir, so I left it alone."
                return make_result("error", "clipboard_rewrite", message)
            write_clipboard(new_text)
        except (OSError, PrivateClipboardError):
            return make_result("error", "clipboard_rewrite", "I couldn't update the clipboard, sir.")
        self._clipboard_before = original
        message = "Rewritten, sir. It's on your clipboard. Say 'restore my clipboard' to undo it."
        return make_result("ok", "clipboard_rewrite", message)

    def _restore_clipboard(self) -> dict[str, Any]:
        if self._clipboard_before is None:
            return make_result("ok", "clipboard_restore", "There is nothing to put back, sir.")
        try:
            write_clipboard(self._clipboard_before)
        except OSError:
            return make_result("error", "clipboard_restore", "I couldn't update the clipboard, sir.")
        self._clipboard_before = None
        return make_result("ok", "clipboard_restore", "Your earlier text is back, sir.")

    def take_private_context(self, raw_transcript: str) -> PrivateContext | None:
        """Hand over, once, what the user asked the model to look at."""
        private, self._private = self._private, None
        if private is None and (notes := self.notes_to_summarize(raw_transcript)):
            private = PrivateContext("notes", NOTES_INSTRUCTION, text=notes)
        return private

    def _execute_pending(self, pending: PendingConfirmation) -> dict[str, Any]:
        """Carry out a confirmed action; tools not listed here are refused."""
        if pending.tool_name == "media_focus":
            return control_media_focus(pending.kwargs["action"], _python_confirmed=True)
        if pending.tool_name == "apps":
            return manage_app(
                pending.kwargs["operation"],
                pending.kwargs["app_name"],
                _python_confirmed=True,
            )
        if pending.tool_name == "screen":
            self._may_look_at_screen = True
            return self._capture_screen(**pending.kwargs)
        if pending.tool_name == "watch" and self.watch is not None:
            self.watch.start(**pending.kwargs)
            message = (
                f"Watching, sir, for up to {WATCH_MINUTES} minutes. "
                "Say 'stop watch mode' to end it."
            )
            return make_result("ok", "watch_start", message)
        if pending.tool_name == "notes":
            return delete_notes(self.repository, pending.kwargs["ids"], self._note_memory)
        return make_result(
            "error",
            pending.action,
            f"Unsupported pending confirmation tool '{pending.tool_name}'.",
        )

    def _handle_pending_confirmation(
        self, normalized: str, raw_transcript: str
    ) -> tuple[bool, FastPathMatch | None]:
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
        is_confirm = _YES_AND.sub("", normalized) in _CONFIRM_WORDS and (
            normalized != "close it" or pending.action == "app_close"
        )
        is_confirm = is_confirm or self._is_yes_to_delete(normalized)
        if is_confirm:
            self._reprompted_pending = None
            res = self.runner.run_confirmed(lambda: self._execute_pending(pending))
            if self._private is not None:  # Approved, so the model answers the question now
                return (True, None)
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

        other_match = None
        if not is_compound_command(normalized):
            other_match = self._match_single_intent(normalized)
        other_match = other_match or self._match_chrome(raw_transcript)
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
                    private=result["action"] in _PRIVATE_ACTIONS,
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
                    private=pending.tool_name == "notes",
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
        if command is None or self._is_yes_to_delete(normalize_transcript(raw_transcript)):
            return None
        if command.action == "delete" and command.is_vague and not self._note_memory.spoken_ids:
            return None
        if command.action == "summarize":
            if notes_for_summary(self.repository):
                return None
            result = make_result("ok", "notes_summary", "You have no notes to summarize, sir.")
        else:
            result = self._notes(command)
        return FastPathMatch(
            tool_name="notes",
            result=result,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            private=True,
        )

    def _notes(self, command: NoteCommand) -> dict[str, Any]:
        if command.action == "delete":
            return self._delete_notes(command)
        return self.runner.run(
            "notes",
            command.action,
            lambda: run_note_command(
                self.repository,
                command,
                export_dir=self.notes_export_dir,
                memory=self._note_memory,
            ),
        )

    def _delete_notes(self, command: NoteCommand) -> dict[str, Any]:
        """Read back what would be deleted and wait for a yes."""
        rows, reply = choose_to_delete(self.repository, command, self._note_memory)
        if not rows:
            return reply
        ids = tuple(row["id"] for row in rows)
        result = self.runner.run(
            "notes",
            "delete",
            lambda: delete_notes(self.repository, ids, self._note_memory),
            pending_action="note_delete",
            pending_kwargs={"ids": ids},
            prompt=reply["message"],
        )
        return self._shorten_confirmation_prompt(result)

    def _is_yes_to_delete(self, normalized: str) -> bool:
        pending = self.confirmation_gate.get_active()
        asked = pending is not None and pending.action == "note_delete"
        return asked and normalized in _CONFIRM_DELETE_WORDS

    def _timers(self, command: TimerCommand) -> dict[str, Any]:
        return self.runner.run(
            "timers", command.action, lambda: run_timer_command(self.repository, command)
        )

    @property
    def awaiting_answer(self) -> bool:
        """True while Jarvis's own question, such as "Which one, sir?", can be answered."""
        asked = self._open_question
        if asked is not None and time.monotonic() - asked.asked_at > QUESTION_TTL_S:
            self._open_question = None
        return self._open_question is not None

    def forget_question(self) -> None:
        """Forget what was being talked about, after "thank you"."""
        self._open_question = None
        self._screen_is_topic = False

    def _answer(self, asked: _OpenQuestion, normalized: str) -> FastPathMatch | None:
        """Finish the command Jarvis asked about, or return None if this is no clear answer."""
        if normalized in NEVER_MIND:
            return self._reply(asked, make_result("ok", "question_dropped", "Very well, sir."))
        command = answer_question(asked.question, normalized)
        if command is None:
            return None
        if isinstance(command, NoteCommand):
            return self._reply(asked, self._notes(command))
        return self._reply(asked, self._timers(command))

    @staticmethod
    def _reply(asked: _OpenQuestion, result: dict[str, Any]) -> FastPathMatch:
        return FastPathMatch(
            tool_name=_QUESTION_TOOLS[asked.question.kind],
            result=result,
            latency_ms=0.0,
            private=asked.private,
        )

    def notes_to_summarize(self, raw_transcript: str) -> str | None:
        """Return the notes text only when the user asked for a summary of it."""
        command = parse_note_command(raw_transcript)
        if command is None or command.action != "summarize":
            return None
        text = notes_for_summary(self.repository, self._note_memory)
        self.runner.run(
            "notes", "summarize", lambda: make_result("ok", "notes_summary", "Notes shared.")
        )
        return text or None

    def _needs_web(self, normalized: str) -> bool:
        if self.web_daily_cap is None:
            return False
        last = self._last_web_question
        just_answered = last is not None and time.monotonic() - last < WEB_FOLLOW_UP_S
        return needs_web(normalized, just_answered=just_answered)

    def _web_limit_reached(self, normalized: str) -> tuple[str, dict[str, Any]] | None:
        """Say so when today's web questions are used up, rather than answer from memory."""
        if not self._needs_web(normalized):
            return None
        if self.repository.count_web_requests_today() < (self.web_daily_cap or 0):
            return None
        message = f"That needs the web, sir, and today's limit of {self.web_daily_cap} is used up."
        return ("web_search", make_result("unsupported", "web_search", message))

    def take_web_question(self, raw_transcript: str) -> bool:
        """Return True, and log it, when the model should answer this from the web."""
        if not self._needs_web(normalize_transcript(raw_transcript)):
            self._last_web_question = None
            return False
        self._last_web_question = time.monotonic()
        self.runner.run("web", "search", lambda: make_result("ok", "web_search", "Searching."))
        return True

    def route(self, raw_transcript: str) -> FastPathMatch | None:
        """Attempt deterministic local routing; return None to fall through to Vertex AI."""
        self._private = None
        self._screen_was_topic, self._screen_is_topic = self._screen_is_topic, False
        self._play_requested = False
        match = self._route(raw_transcript)
        if match is not None and match.result["action"] == "media_play":
            self._play_requested = match.result["status"] == "ok"
        return match

    def _route(self, raw_transcript: str) -> FastPathMatch | None:
        normalized = normalize_transcript(raw_transcript)
        asked = self._open_question if normalized and self.awaiting_answer else None
        if asked is None:
            return self._remember_question(self._route_command(raw_transcript, normalized))

        # Order: a clear answer, then a new command, then ask once more
        self._open_question = None
        match = self._answer(asked, normalized)
        wants_text = asked.question.kind in ("note_text", "watch_for")
        if match is None:
            match = self._route_command(raw_transcript, normalized, exact=wants_text)
            if self._private is not None:
                return None
        if match is None and asked.question.kind == "watch_for":
            result = self._start_watching(answer_watch_question(raw_transcript))
            match = FastPathMatch("watch", self._shorten_confirmation_prompt(result), 0.0)
        elif match is None and wants_text:
            said = raw_transcript.strip(" .,")
            changing = asked.question.command.action in ("edit", "append")
            command = replace(asked.question.command, **{"new_text" if changing else "text": said})
            match = self._reply(asked, self._notes(command))
        if match is None and not asked.asked_again and len(normalized.split()) <= 3:
            self._open_question = replace(asked, asked_at=time.monotonic(), asked_again=True)
            message = f"Sorry, I didn't catch that. {asked.message}"
            return self._reply(asked, make_result("ok", "question_repeated", message))
        return self._remember_question(match)

    def _remember_question(self, match: FastPathMatch | None) -> FastPathMatch | None:
        """Keep the question a command just asked, so the next reply can answer it."""
        if match is not None and (question := take_question(match.result)) is not None:
            message = str(match.result["message"])
            self._open_question = _OpenQuestion(question, message, match.private, time.monotonic())
        return match

    def _route_command(
        self, raw_transcript: str, normalized: str, *, exact: bool = False
    ) -> FastPathMatch | None:
        """Match a command; with `exact`, do not guess at misheard ones."""
        t0 = time.perf_counter()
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
        waiting = self.confirmation_gate.get_active()
        if (note_match := self._match_notes(raw_transcript)) is not None:
            if waiting is not None:  # Deleting a note asks a new question, which must stay
                self._drop_if_waiting(waiting)
            return note_match

        # Check active confirmation gate first (applies strictly to the direct reply)
        handled, pending_res = self._handle_pending_confirmation(normalized, raw_transcript)
        if handled:
            return pending_res

        match_result = self._match_command(normalized)
        if match_result is None and not exact:
            if location := parse_location_command(raw_transcript):
                match_result = ("location", self._location(location))
            elif chrome := self._match_chrome(raw_transcript):
                match_result = chrome
            elif action := parse_clipboard_command(normalized):
                match_result = self._clipboard(action, raw_transcript)
            else:
                match_result = self._match_screen(normalized, raw_transcript)
            if self._private is not None:
                return None
        if match_result is None and not exact and (corrected := correct_misheard(normalized)):
            match_result = self._match_command(corrected)
        if (
            match_result is None
            and not exact
            and (routine_result := self._match_misheard_routine(normalized))
        ):
            match_result = ("routine", routine_result)
        if match_result is None and not exact:
            match_result = self._web_limit_reached(normalized)
        if match_result is None and not exact and (question := self._ask_for_place(normalized)):
            match_result = ("web_search", question)
        if match_result is None:
            return None

        tool_name, result = match_result
        if tool_name != "routine":  # A routine words its own question
            result = self._shorten_confirmation_prompt(result)

        return FastPathMatch(
            tool_name=tool_name,
            result=result,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            private=tool_name in ("clipboard", "location")
            or result["action"] in _PRIVATE_ACTIONS,
        )

    def _match_chrome(self, request: str) -> tuple[str, dict[str, Any]] | None:
        command = parse_chrome_command(request, self.repository.list_chrome_profiles())
        return self._chrome(command) if command is not None else None

    def _match_command(self, text: str) -> tuple[str, dict[str, Any]] | None:
        """Match one command; compound ones not known here always go to Vertex AI."""
        # Single commands that may contain "and" are matched before the compound check
        if and_match := self._match_with_and(text):
            return and_match
        return None if is_compound_command(text) else self._match_single_intent(text)

    def _match_with_and(self, text: str) -> tuple[str, dict[str, Any]] | None:
        """Match timers ("1 hour and 30 minutes"), routine names and "battery and ram" checks."""
        is_watching = self.watch is not None and self.watch.is_running
        if control := parse_watch_control(text, is_watching=is_watching):
            return self._control_watch(control)
        if routine_result := self._match_routine(text):
            return ("routine", routine_result)
        if command := parse_timer_command(text):
            return ("timers", self._timers(command))
        if several := parse_several_timers(text):
            return (
                "timers",
                self.runner.run("timers", "set", lambda: set_several(self.repository, several)),
            )
        if perf_pair := self._match_performance_pair(text):
            return ("performance", perf_pair)
        return None

    def _match_routine(self, text: str) -> dict[str, Any] | None:
        """Handle "run study mode", "switch off study mode" and "list my routines"."""
        if key := self._routine_to_stop(text):
            return self._stop_routine(key)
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

    def _routine_to_stop(self, text: str, cutoff: float = 1.0) -> str | None:
        """Return the routine named in "switch off study mode", or None."""
        m = _STOP_ROUTINE.fullmatch(text)
        if m is None:
            return None
        spoken = m.group(1) or m.group(2)
        routines = self.routines.routines
        key = closest(short_name(spoken), routines, cutoff)
        if key is None:
            return None
        is_full_name = spoken == normalize_transcript(routines[key].name)
        return key if is_full_name or spoken.endswith((" mode", " routine")) else None

    def _save_levels(self, routine: Routine) -> None:
        """Remember the volume and brightness a routine is about to change."""
        earlier = self._before_routine.get(short_name(routine.name), {})
        before: dict[str, dict[str, Any]] = {}
        for tool, read in (("volume", self._volume), ("brightness", self._brightness)):
            steps = [step for step in routine.steps if step.tool == tool]
            if not steps:
                continue
            now = read("get")[1]["data"]
            # Started twice: while its level is still in place, keep the original one
            unchanged = steps[-1].action == "set" and now.get(f"{tool}_percent") == steps[-1].level
            before[tool] = earlier[tool] if unchanged and tool in earlier else now
        self._before_routine[short_name(routine.name)] = before

    def _stop_routine(self, key: str) -> dict[str, Any]:
        """Put the volume and brightness back; apps and media are left alone."""
        name = self.routines.routines[key].name
        title = f"{name[:1].upper()}{name[1:]}"
        before = self._before_routine.pop(key, None)
        if before is None:
            return make_result("ok", "routine_stop", f"{title} isn't on, sir.")
        restored: list[str] = []
        failed: list[str] = []
        volume = before.get("volume", {})
        if (level := volume.get("volume_percent")) is not None:
            results = [
                self._volume("set", level)[1],
                self._volume("mute" if volume.get("muted") else "unmute")[1],
            ]
            ok = all(r["status"] == "ok" for r in results)
            (restored if ok else failed).append(f"the volume to {level}")
        if (level := before.get("brightness", {}).get("brightness_percent")) is not None:
            ok = self._brightness("set", level)[1]["status"] == "ok"
            (restored if ok else failed).append(f"the brightness to {level}")
        message = f"{title} is off, sir."
        if restored:
            message += f" I put {join_phrases(restored)} again."
        if failed:
            message += f" I couldn't put back {join_phrases(failed)}."
        return make_result("error" if failed and not restored else "ok", "routine_stop", message)

    def _match_misheard_routine(self, text: str) -> dict[str, Any] | None:
        """Handle "run steady mode" for study mode, or a name whose "run" was not heard."""
        routines = self.routines.routines
        m = _RUN_ROUTINE.fullmatch(text)
        if m is None:
            routine = routines.get(short_name(text))
            is_full_name = routine is not None and text == normalize_transcript(routine.name)
            if routine and is_full_name:
                return self._run_routine(routine)
            key = self._routine_to_stop(text, cutoff=ROUTINE_MATCH)
            return self._stop_routine(key) if key else None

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
        if start == 0 and confirmed is None:
            self._save_levels(routine)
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
        # One skipped step is spoken but is not an alarm; the HUD turns red only if all failed
        status = "ok" if any(r["status"] == "ok" for r in results) else "error"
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
        if _PLAY.fullmatch(text):
            return self._media("play")
        if re.fullmatch(rf"pause{_MEDIA}", text):
            return self._media("pause")
        if re.fullmatch(r"(?:play pause|toggle playback|toggle media)", text):
            return self._media("play_pause")
        if re.fullmatch(r"(?:next|next track|next song|skip|skip track|skip song)", text):
            return self._media("next_track")
        if re.fullmatch(r"(?:previous|prev|previous track|previous song|last track|last song|go back)", text):
            return self._media("prev_track")
        if re.fullmatch(rf"stop(?! ?$){_MEDIA}", text):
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
