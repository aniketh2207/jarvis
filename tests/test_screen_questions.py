"""Tests for "what's on my screen?": permission, privacy, the picture and the HUD indicator."""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.tool_registry import ToolExecutor
from backend.brain.vertex_client import VertexBrainClient
from backend.daemon import HudEventBroadcaster
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.router.screen_questions import asks_to_watch_screen
from backend.system_tools import screen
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

    def _ask_model(self, **request: Any) -> Any:
        self.requests.append(request)
        self.events.append("model")
        return SimpleNamespace(
            text="A made-up error, sir.", function_calls=[], candidates=[], usage_metadata=None
        )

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
