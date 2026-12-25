"""Tests for "what's on my screen?": permission, privacy, the picture and the HUD indicator."""

from __future__ import annotations

import struct
import sys
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from google.genai import types

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.tool_registry import ToolExecutor
from backend.brain.vertex_client import VertexBrainClient
from backend.daemon import HudEventBroadcaster
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.router.screen_questions import asks_to_watch_screen, is_screen_follow_up
from backend.system_tools import screen
from backend.system_tools.clipboard import PrivateClipboardError
from backend.system_tools.contracts import ConfirmationGate

PERMISSION = "That sends a picture of your screen to Google, sir. Go ahead? Yes or no."
PICTURE = b"\x89PNG made-up picture"


class _Jarvis:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True
    ) -> None:
        self.folder = tmp_path
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.events: list[Any] = []
        self.requests: list[Any] = []
        self.spoken: list[str] = []
        self.hud = HudEventBroadcaster()
        monkeypatch.setattr(self.hud, "_dispatch", self._hud_event)
        gate = ConfirmationGate()
        self.router = FastPathRouter(
            repository=self.repo, confirmation_gate=gate, screen_questions=enabled
        )
        self.router.on_private_use = self.hud.emit_private_use
        self.capture_error: OSError | None = None
        self.answer = "A made-up error, sir."
        self.finish_reason = types.FinishReason.STOP
        self.while_thinking: Any = lambda: None
        self.clipboard: str | Exception = "earlier text"
        self.clipboard_version = 1
        monkeypatch.setattr(fast_path, "read_clipboard", self._read_clipboard)
        monkeypatch.setattr(fast_path, "write_clipboard", self.copy_by_hand)
        monkeypatch.setattr(fast_path, "clipboard_version", lambda: self.clipboard_version)
        monkeypatch.setattr(screen, "is_locked", lambda: False)
        monkeypatch.setattr(fast_path, "capture_png", self._capture)
        self.brain = VertexBrainClient(
            repository=self.repo,
            circuit_breaker=DailyCircuitBreaker(self.repo, daily_cap=50),
            tool_executor=ToolExecutor(repository=self.repo, confirmation_gate=gate),
            client=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=self._ask_model,
                    generate_content_stream=lambda **request: iter([self._ask_model(**request)]),
                )
            ),
        )

    def _hud_event(self, payload: dict[str, Any]) -> None:
        if payload["type"] == "private_use":
            self.events.append(("hud", payload["what"]))

    def _capture(self, area: str) -> bytes:
        self.events.append(("capture", area))
        if self.capture_error:
            raise self.capture_error
        return PICTURE

    def _read_clipboard(self) -> str:
        if isinstance(self.clipboard, Exception):
            raise self.clipboard
        return self.clipboard

    def copy_by_hand(self, text: str) -> None:
        self.clipboard, self.clipboard_version = text, self.clipboard_version + 1

    def _ask_model(self, **request: Any) -> Any:
        self.requests.append(request)
        self.events.append("model")
        self.while_thinking()
        candidates = [SimpleNamespace(finish_reason=self.finish_reason, content=None)]
        return SimpleNamespace(
            text=self.answer, function_calls=[], candidates=candidates, usage_metadata=None
        )

    def look(self) -> None:
        """Ask about the screen and allow the picture."""
        self.say("What's on my screen?")
        self.say("yes")
        self.events.clear()

    def say(self, transcript: str) -> str:
        def speak(text: Any, **_kw: Any) -> Any:
            self.spoken.append(text if isinstance(text, str) else " ".join(text))
            return SimpleNamespace(
                chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0
            )

        process_transcript(
            transcript=transcript, stt_ms=0.0, wake_label="test", repo=self.repo, brain=self.brain,
            tts=SimpleNamespace(free_tier_limit=1, speak=speak),  # type: ignore[arg-type]
            fast_path=self.router, hud=self.hud,
        )
        return self.spoken[-1]


@pytest.fixture
def jarvis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Jarvis:
    return _Jarvis(tmp_path, monkeypatch)


def test_permission_is_asked_once_and_the_hud_shows_it_throughout(jarvis: _Jarvis) -> None:
    assert jarvis.say("What does this error mean?") == PERMISSION
    assert jarvis.events[-1:] != ["model"] and ("capture", "window") not in jarvis.events

    jarvis.events.clear()
    assert jarvis.say("yes") == "A made-up error, sir."
    assert jarvis.events == [("hud", "screen"), ("capture", "window"), "model", ("hud", "")]
    picture, words = jarvis.requests[0]["contents"][0].parts
    assert picture.inline_data.data == PICTURE
    assert words.text == "What does this error mean?"  # Not the "yes"
    assert jarvis.requests[0]["config"].tools is None

    jarvis.say("What's on my screen?")
    assert ("capture", "screen") in jarvis.events and len(jarvis.requests) == 2


@pytest.mark.parametrize("reply", ["no", "what's the capital of France"])
def test_nothing_is_taken_without_a_yes(jarvis: _Jarvis, reply: str) -> None:
    jarvis.say("What's on my screen?")
    jarvis.say(reply)
    assert not any(event[0] == "capture" for event in jarvis.events)
    assert jarvis.say("What's on my screen?") == PERMISSION  # Still not allowed


def test_the_picture_and_answer_are_not_kept(jarvis: _Jarvis) -> None:
    jarvis.say("What's on my screen?")
    jarvis.say("yes")
    assert "made-up" not in str(jarvis.brain.memory.get_turns())
    jarvis.say("What's the capital of France?")
    assert "PNG" not in str(jarvis.requests[-1]["contents"])
    assert jarvis.router.take_private_context("anything") is None
    assert all(PICTURE not in f.read_bytes() for f in jarvis.folder.rglob("*") if f.is_file())
    calls = [(c["tool"], c["status"]) for c in jarvis.repo.list_recent_tool_calls(limit=5)]
    assert calls == [("screen", "ok"), ("screen", "needs_confirmation")]


def test_a_failed_picture_is_explained_and_the_indicator_goes_off(jarvis: _Jarvis) -> None:
    jarvis.capture_error = OSError("no desktop")
    jarvis.say("What's on my screen?")
    assert jarvis.say("yes") == "I couldn't take a picture of the screen, sir."
    assert jarvis.requests == [] and jarvis.events[-1] == ("hud", "")


def test_it_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, enabled=False)
    assert jarvis.say("What's on my screen?") == "Looking at the screen is switched off, sir."
    assert jarvis.events == [] and jarvis.requests == []


def test_it_answers_even_while_a_question_is_open(jarvis: _Jarvis) -> None:
    jarvis.say("take a note")
    jarvis.router.forget_question()
    jarvis.say("What's on my screen?")
    jarvis.say("yes")
    jarvis.say("set a timer")  # Asks how long
    jarvis.say("explain this error")
    assert jarvis.spoken[-1] == "A made-up error, sir."


@pytest.mark.parametrize(
    "spoken",
    ["Watch my screen.", "Can you keep an eye on my screen?", "Start watch mode",
     "Watch my screen and tell me when the download finishes"],
)
def test_watching_is_not_possible_yet_but_one_look_is_offered(
    jarvis: _Jarvis, spoken: str
) -> None:
    jarvis.say("What's on my screen?")
    jarvis.say("yes")
    jarvis.events.clear()
    assert jarvis.say(spoken).startswith("I can't keep watching yet, sir.")  # Asks every time
    assert jarvis.events == []
    assert jarvis.say("yes") == "A made-up error, sir."
    assert jarvis.requests[-1]["contents"][0].parts[1].text == "What is on my screen?"


@pytest.mark.parametrize("spoken", ["Watch a movie", "Set my watch", "Play watch mode by someone"])
def test_other_watching_is_left_alone(spoken: str) -> None:
    assert not asks_to_watch_screen(normalize_transcript(spoken))


@pytest.mark.parametrize(
    "spoken",
    ["What does that second line mean?", "Read line three", "How do I fix it?", "Explain that",
     "What does that error mean?", "Tell me more", "What does it mean and how do I fix it?",
     "Will it delete my files?", "What does this mean?"],
)
def test_a_follow_up_uses_the_same_picture(jarvis: _Jarvis, spoken: str) -> None:
    jarvis.look()
    assert jarvis.say(spoken) == "A made-up error, sir."
    assert jarvis.events == [("hud", "screen"), "model", ("hud", "")]  # No new picture
    picture, words = jarvis.requests[-1]["contents"][0].parts
    assert picture.inline_data.data == PICTURE
    assert words.text == f'{spoken} (Earlier I asked: "What\'s on my screen?")'
    assert jarvis.repo.list_recent_tool_calls(limit=1)[0]["action"] == "follow_up"


def test_after_another_subject_only_a_named_part_is_a_follow_up(jarvis: _Jarvis) -> None:
    jarvis.look()
    jarvis.say("What's the capital of France?")
    jarvis.say("Explain that")
    assert "PNG" not in str(jarvis.requests[-1]["contents"])
    jarvis.say("What does the second line say?")
    assert "PNG" in str(jarvis.requests[-1]["contents"])


@pytest.mark.parametrize("spoken", ["Explain this error", "What's on my screen?"])
def test_a_new_picture_replaces_the_old_one(jarvis: _Jarvis, spoken: str) -> None:
    jarvis.look()
    jarvis.say(spoken)
    assert jarvis.events[1][0] == "capture"
    jarvis.capture_error = OSError("no desktop")
    jarvis.say(spoken)
    jarvis.say("What does the second line say?")
    assert "PNG" not in str(jarvis.requests[-1]["contents"])  # Not an older picture


@pytest.mark.parametrize(
    "spoken",
    ["What time is it?", "How's it going?", "Is it raining?", "What is the bottom line?",
     "What's the last line of the poem Ozymandias?", "What is the second largest city in India?",
     "Which country has the most people that live in cities today?", "Turn it off",
     "Read that and set a timer for five minutes", "Explain that and open Chrome",
     "How long does it take to boil an egg?", "Is it windy outside?", "What day was it yesterday?",
     "What else can you do?", "What do my notes say about it?", "Tell me when it is 5 pm",
     "When did India win the last title?", "How do I add a second column?"],
)
def test_ordinary_questions_are_not_follow_ups(spoken: str) -> None:
    assert not is_screen_follow_up(normalize_transcript(spoken), is_topic=True)


def test_thank_you_ends_the_subject(jarvis: _Jarvis) -> None:
    jarvis.look()
    jarvis.say("Thank you")
    jarvis.say("Explain that")
    assert "PNG" not in str(jarvis.requests[-1]["contents"])


def test_the_picture_is_dropped_when_the_time_is_up() -> None:
    memory = screen.PictureMemory(keep_for_s=0.05)
    memory.keep(PICTURE, "first")
    memory.keep(PICTURE, "second")
    assert "made-up" not in repr(memory.get())
    deadline = time.monotonic() + 5
    while memory._kept is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert memory._kept is None  # Without anyone asking for it


def test_the_picture_is_dropped_when_the_pc_is_locked(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis.look()
    monkeypatch.setattr(screen, "is_locked", lambda: True)
    jarvis.say("What does the second line say?")
    assert "PNG" not in str(jarvis.requests[-1]["contents"])


def test_copying_uses_the_exact_text_and_can_be_undone(jarvis: _Jarvis) -> None:
    jarvis.look()
    jarvis.answer = "```text\nKeyError: 'humidity'\n  at line 42\n```"
    assert jarvis.say("Copy that error") == (
        "Copied, sir. I read it from a picture, so check it before you rely on it. "
        "Say 'restore my clipboard' to undo it."
    )
    assert jarvis.clipboard == "KeyError: 'humidity'\n  at line 42"
    assert jarvis.events == [("hud", "screen"), "model", ("hud", "")]
    assert jarvis.requests[-1]["config"].temperature == 0
    assert "humidity" not in str(jarvis.brain.memory.get_turns())
    assert all(b"humidity" not in f.read_bytes() for f in jarvis.folder.rglob("*") if f.is_file())
    jarvis.say("Restore my clipboard")
    assert jarvis.clipboard == "earlier text"


@pytest.mark.parametrize(
    "error",
    ["0xC0000005", "at foo (C:\\Users\\me\\app\\index.js:10:15)", "src/App2.tsx:42:13 - error TS2322"],
)
def test_error_codes_and_paths_are_not_taken_for_passwords(jarvis: _Jarvis, error: str) -> None:
    jarvis.look()
    jarvis.answer = error
    jarvis.say("Copy the whole error")
    assert jarvis.clipboard == error


def test_the_whole_screen_is_taken_when_it_is_named(jarvis: _Jarvis) -> None:
    jarvis.look()
    jarvis.say("Copy the text on my screen")
    assert ("capture", "screen") in jarvis.events


def test_copying_without_a_picture_asks_for_one(jarvis: _Jarvis) -> None:
    jarvis.answer = "Disk full"
    assert jarvis.say("Copy that error") == PERMISSION
    assert jarvis.clipboard == "earlier text"
    jarvis.say("yes")
    assert ("capture", "window") in jarvis.events and jarvis.clipboard == "Disk full"


@pytest.mark.parametrize(
    ("answer", "reply"),
    [
        ("NOTHING_TO_COPY", "I couldn't find that in the picture"),
        ("password: hunter2!", "That may hold a password"),
        ("", "I couldn't finish that"),
    ],
)
def test_the_clipboard_is_left_alone_when_there_is_nothing_safe_to_copy(
    jarvis: _Jarvis, answer: str, reply: str
) -> None:
    jarvis.look()
    jarvis.answer = answer
    assert jarvis.say("Copy the second line").startswith(reply)
    assert jarvis.clipboard == "earlier text"


def test_a_cut_off_copy_or_a_changed_clipboard_changes_nothing(jarvis: _Jarvis) -> None:
    jarvis.look()
    jarvis.while_thinking = lambda: jarvis.copy_by_hand("something newer")
    assert jarvis.say("Copy that error").startswith("You copied something else in the meantime")
    assert jarvis.clipboard == "something newer"
    jarvis.while_thinking = lambda: None
    jarvis.finish_reason = types.FinishReason.MAX_TOKENS
    assert jarvis.say("Copy that error").startswith("I couldn't finish that")
    assert jarvis.clipboard == "something newer"


@pytest.mark.parametrize("before", ["", "password: hunter2!", PrivateClipboardError()])
def test_undo_is_offered_only_for_text_that_may_be_kept(
    jarvis: _Jarvis, before: str | Exception
) -> None:
    jarvis.look()
    jarvis.say("Copy that error")  # Keeps "earlier text", which must not come back later
    jarvis.clipboard = before
    assert "restore" not in jarvis.say("Copy that error")
    assert jarvis.say("Restore my clipboard") == "There is nothing to put back, sir."


def test_pictures_are_shrunk_but_never_enlarged() -> None:
    assert screen.scaled_size(3840, 2160) == (1600, 900)
    assert screen.scaled_size(1000, 2000) == (800, 1600)
    assert screen.scaled_size(640, 480) == (640, 480)


def test_png_keeps_every_pixel() -> None:
    picture = np.random.default_rng(1).integers(0, 256, (7, 5, 3), dtype=np.uint8)
    png = screen.encode_png(picture)
    start = png.index(b"IDAT")
    size = struct.unpack(">I", png[start - 4 : start])[0]
    rows = np.frombuffer(zlib.decompress(png[start + 4 : start + 4 + size]), np.uint8).reshape(7, 16)
    assert (rows[:, 0] == 2).all()
    decoded = np.cumsum(rows[:, 1:], axis=0, dtype=np.uint8).reshape(7, 5, 3)
    assert (decoded == picture).all()


@pytest.mark.skipif(sys.platform == "win32", reason="Only other systems lack screen capture")
def test_other_systems_get_a_clear_error() -> None:
    with pytest.raises(OSError, match="only works on Windows"):
        screen.capture_png("screen")
