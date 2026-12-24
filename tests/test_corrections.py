"""Tests for repairing commands that speech recognition got slightly wrong."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.audio.stt import build_vocabulary_hint
from backend.db.repository import JarvisRepository
from backend.main import is_dismissal_or_noise, is_wake_phrase
from backend.router.corrections import closest, correct_misheard
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.system_tools.contracts import ConfirmationGate


@pytest.mark.parametrize(
    ("heard", "meant"),
    [
        ("time for 10 minutes.", "set a timer for 10 minutes"),
        ("So timer for 10 minutes.", "set a timer for 10 minutes"),
        ("I have one minute to the timer.", "add 1 minute to the timer"),
        ("One minute to the timer.", "add 1 minute to the timer"),
        ("snows for one minute.", "snooze the timer for 1 minute"),
        ("Snow's a timer for one minute.", "snooze the timer for 1 minute"),
        ("Smooth for one minute.", "snooze the timer for 1 minute"),
        ("Snoozed the timer.", "snooze the timer"),
        ("Close Noted.", "close notepad"),
        ("Close not back.", "close notepad"),
        ("open crome", "open chrome"),
        ("not the screen", "lock the screen"),
    ],
)
def test_misheard_commands_are_repaired(heard: str, meant: str) -> None:
    assert correct_misheard(normalize_transcript(heard)) == meant


@pytest.mark.parametrize(
    "spoken",
    [
        "time for a break",
        "it snows in december",
        "use the timer",
        "look at the screen",
        "open spotify",
        "open notebook",
        "close curser",  # Closing Cursor does not ask first, so it is never guessed
        "what time is it",
        "I have one minute",
    ],
)
def test_other_sentences_are_left_alone(spoken: str) -> None:
    assert correct_misheard(normalize_transcript(spoken)) is None


def test_a_repaired_destructive_command_still_asks(tmp_path: Path) -> None:
    router = FastPathRouter(
        repository=JarvisRepository(tmp_path / "jarvis.db"), confirmation_gate=ConfirmationGate()
    )
    for heard, question in (
        ("Close not back.", "Close Notepad? Yes or no."),
        ("not the screen", "Lock the screen? Yes or no."),
    ):
        match = router.route(heard)
        assert match is not None and match.result["message"] == question


def test_closest_refuses_a_tie() -> None:
    assert closest("cat", ["bat", "hat"], 0.5) is None


def test_routine_names_are_in_the_vocabulary_hint() -> None:
    assert "Run study mode." in build_vocabulary_hint(["study mode"])


@pytest.mark.parametrize(
    ("heard", "expected"), [("Hey Jarvis.", True), ("Jarvis", True), ("Hey Jarvis, mute", False)]
)
def test_is_wake_phrase(heard: str, expected: bool) -> None:
    assert is_wake_phrase(heard) is expected


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("Thank you Jarvis, you can be on standby.", True),
        ("Good day.", True),
        ("thank you jarvis open chrome", False),
    ],
)
def test_goodbyes(spoken: str, expected: bool) -> None:
    assert is_dismissal_or_noise(spoken)[0] is expected


def test_open_jarvis_workspace_keeps_its_name() -> None:
    assert normalize_transcript("Open workspace Jarvis.") == "open workspace jarvis"
