"""Tests for timer parsing, storage, announcements and the voice loop's timer handling."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

import backend.main as main_mod
from backend.config import load_settings
from backend.daemon import HudEventBroadcaster, create_daemon_app
from backend.db.repository import JarvisRepository
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.router.timer_commands import parse_duration, parse_timer_command
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.timers import (
    TimerCommand,
    TimerSelector,
    run_timer_command,
    take_due_announcement,
    timer_snapshot,
)

NOW = 1_000_000.0


@pytest.fixture
def repo(tmp_path: Path) -> JarvisRepository:
    return JarvisRepository(tmp_path / "jarvis.db")


def _say(repo: JarvisRepository, text: str, now: float = NOW) -> dict[str, Any]:
    command = parse_timer_command(normalize_transcript(text))
    assert command is not None, text
    return run_timer_command(repo, command, now=now)


@pytest.mark.parametrize(
    ("spoken", "seconds"),
    [
        ("10 minutes", 600),
        ("1 hour 30 minutes", 5400),
        ("one hour and thirty minutes", 5400),
        ("half an hour", 1800),
        ("an hour and a half", 5400),
        ("1.5 hours", 5400),
        ("two and a half minutes", 150),
        ("a quarter of an hour", 900),
        ("three quarters of an hour", 2700),
        ("90 seconds", 90),
        ("10", None),
        ("30 minutes 1 hour", None),
        ("10 minutes and open notepad", None),
    ],
)
def test_parse_duration(spoken: str, seconds: int | None) -> None:
    assert parse_duration(normalize_transcript(spoken)) == seconds


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("Set a timer for 10 minutes.", TimerCommand("set", 600)),
        ("Hey Jarvis, set a ten-minute timer for pasta", TimerCommand("set", 600, "pasta")),
        (
            "Remind me to drink water in 30 minutes.",
            TimerCommand("set", 1800, "drink water", is_reminder=True),
        ),
        (
            "remind me in an hour to buy milk and eggs",
            TimerCommand("set", 3600, "buy milk and eggs", is_reminder=True),
        ),
        ("How long is left?", TimerCommand("list")),
        ("Cancel the timer.", TimerCommand("cancel")),
        ("cancel all timers", TimerCommand("cancel", selector=TimerSelector(everything=True))),
        (
            "cancel the 10 minute timer",
            TimerCommand("cancel", selector=TimerSelector(duration_s=600)),
        ),
        ("add five more minutes", TimerCommand("add", 300)),
        ("take 2 minutes off the timer", TimerCommand("subtract", 120)),
        (
            "change the pasta timer to 20 minutes",
            TimerCommand("change", 1200, selector=TimerSelector(text="pasta")),
        ),
        ("rename the timer to pasta", TimerCommand("rename", label="pasta")),
        ("snooze for 10 minutes", TimerCommand("snooze", 600)),
    ],
)
def test_parse_timer_command(spoken: str, expected: TimerCommand) -> None:
    assert parse_timer_command(normalize_transcript(spoken)) == expected


@pytest.mark.parametrize(
    "spoken",
    [
        "set a timer for 10 minutes and open notepad",
        "set a timer for 10 minutes then mute",
        "give me a minute",
        "what time is it",
        "set volume to 40",
        "close notepad",
    ],
)
def test_other_sentences_are_not_timer_commands(spoken: str) -> None:
    assert parse_timer_command(normalize_transcript(spoken)) is None


def test_set_edit_rename_and_cancel(repo: JarvisRepository) -> None:
    assert _say(repo, "set a timer for 10 minutes")["message"] == "Timer set for 10 minutes, sir."
    assert "9 minutes left" in _say(repo, "how long is left", NOW + 60)["message"]

    _say(repo, "add 5 minutes to the timer", NOW + 60)
    assert repo.list_timers()[0]["due_at"] == NOW + 900
    _say(repo, "take 2 minutes off", NOW + 60)
    assert repo.list_timers()[0]["due_at"] == NOW + 780
    assert _say(repo, "take 20 minutes off the timer", NOW + 60)["status"] == "error"
    _say(repo, "change the timer to 20 minutes", NOW + 60)
    assert repo.list_timers()[0]["due_at"] == NOW + 60 + 1200

    _say(repo, "rename the timer to pasta")
    assert timer_snapshot(repo)[0]["name"] == "pasta timer"
    assert _say(repo, "cancel the pasta timer")["status"] == "ok"
    assert repo.list_timers() == []
    assert _say(repo, "cancel the timer")["status"] == "error"


def test_ambiguous_timer_is_never_guessed(repo: JarvisRepository) -> None:
    _say(repo, "set a timer for 10 minutes")
    _say(repo, "set a timer for 20 minutes")
    asked = _say(repo, "cancel the timer")
    assert asked["status"] == "ok"  # A question is not a failure
    assert "10 minute timer" in asked["message"] and "20 minute timer" in asked["message"]
    assert len(repo.list_timers()) == 2

    _say(repo, "cancel the 10 minute timer")
    assert [t["duration_s"] for t in repo.list_timers()] == [1200]
    _say(repo, "cancel all timers")
    assert repo.list_timers() == []


@pytest.mark.parametrize(
    ("spoken", "reply"),
    [
        ("set a timer", "For how long, sir?"),
        ("remind me to call mom at 5 pm", "In how long, sir?"),
        ("set a timer for 25 hours", "Timers can run for up to 24 hours, sir."),
    ],
)
def test_unusable_times_are_explained(repo: JarvisRepository, spoken: str, reply: str) -> None:
    assert _say(repo, spoken)["message"] == reply
    assert repo.list_timers() == []


@pytest.fixture
def router(repo: JarvisRepository) -> FastPathRouter:
    return FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())


def _ask(router: FastPathRouter, spoken: str) -> str | None:
    match = router.route(spoken)
    if match is None:
        return None
    assert "question" not in match.result["data"]
    return str(match.result["message"])


def _minutes(repo: JarvisRepository) -> list[int]:
    return [row["duration_s"] // 60 for row in repo.list_timers()]


@pytest.mark.parametrize(
    ("answer", "left"),
    [
        ("Both.", []),
        ("Vote.", []),
        ("Both, stop both the timers.", []),
        ("all of them", []),
        ("The five minute one.", [10]),
        ("the 5", [10]),
        ("number two", [5]),
        ("The first one.", [10]),
        ("the last one", [5]),
        ("Never mind.", [5, 10]),
    ],
)
def test_answer_which_timer(
    repo: JarvisRepository, router: FastPathRouter, answer: str, left: list[int]
) -> None:
    router.route("set a timer for 10 minutes and one for 5 minutes")
    assert _ask(router, "Stop the timer.") == (
        "Which one, sir? You have a 5 minute timer and a 10 minute timer."
    )
    assert _ask(router, answer) is not None
    assert _minutes(repo) == left
    assert not router.awaiting_answer


def test_answer_finishes_the_original_command(
    repo: JarvisRepository, router: FastPathRouter
) -> None:
    router.route("set a pasta timer for 10 minutes")
    router.route("set a tea timer for 5 minutes")
    router.route("add 1 minute to the timer")
    router.route("the pasta one")
    assert _minutes(repo) == [5, 11]
    router.route("add 1 minute to the timer")
    router.route("both")
    assert _minutes(repo) == [6, 12]


def test_answer_how_long(repo: JarvisRepository, router: FastPathRouter) -> None:
    router.route("set a timer")
    assert _ask(router, "Ten minutes.") == "Timer set for 10 minutes, sir."
    router.route("remind me to call mom")
    assert _ask(router, "in 20 minutes") == "I'll remind you in 20 minutes, sir: call mom."


def test_unclear_answer_is_asked_once_more_then_dropped(
    repo: JarvisRepository, router: FastPathRouter
) -> None:
    router.route("set a timer for 10 minutes and one for 5 minutes")
    router.route("stop the timer")
    assert str(_ask(router, "purple")).startswith("Sorry, I didn't catch that. Which one, sir?")
    assert _ask(router, "purple") is None
    assert _ask(router, "both") is None  # The question is gone
    assert _minutes(repo) == [5, 10]


def test_another_command_replaces_the_question(
    repo: JarvisRepository, router: FastPathRouter
) -> None:
    router.route("set a timer for 10 minutes and one for 5 minutes")
    router.route("stop the timer")
    assert _ask(router, "close chrome") == "Close Chrome? Yes or no."
    assert _ask(router, "vote") == "Sorry, I didn't catch that. Close Chrome? Yes or no."
    assert _minutes(repo) == [5, 10]


def test_an_old_question_expires(
    repo: JarvisRepository, router: FastPathRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    router.route("set a timer for 10 minutes and one for 5 minutes")
    router.route("stop the timer")
    monkeypatch.setattr("backend.router.fast_path.QUESTION_TTL_S", -1.0)
    assert _ask(router, "both") is None
    assert _minutes(repo) == [5, 10]


@pytest.mark.parametrize(
    "spoken",
    ["Cast all the timer.", "Stop both timers", "Both, stop both the timers.", "stop all the timers"],
)
def test_stop_every_timer(repo: JarvisRepository, router: FastPathRouter, spoken: str) -> None:
    router.route("set a timer for 10 minutes and one for 5 minutes")
    assert _ask(router, spoken) == "All timers cancelled, sir."
    assert repo.list_timers() == []


def test_both_is_not_guessed_with_three_timers(
    repo: JarvisRepository, router: FastPathRouter
) -> None:
    for minutes in (5, 10, 15):
        router.route(f"set a timer for {minutes} minutes")
    assert str(_ask(router, "stop both timers")).startswith("Which one, sir?")
    assert len(repo.list_timers()) == 3


@pytest.mark.parametrize("spoken", ["Can you stop the timer, Jarvis?", "stop the timer jarvis"])
def test_name_at_the_end(repo: JarvisRepository, router: FastPathRouter, spoken: str) -> None:
    router.route("set a timer for 5 minutes")
    assert _ask(router, spoken) == "Cancelled the 5 minute timer, sir."


def test_a_reply_in_the_voice_loop_answers_the_question(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    for seconds in (300, 600):
        repo.add_timer(label=None, is_reminder=False, duration_s=seconds, due_at=now + seconds)
    _Loop(repo, tmp_path, monkeypatch, wakes=["wake"], replies=["stop the timer", "both"])
    assert repo.list_timers() == []


def test_timer_survives_restart_and_reports_late(tmp_path: Path) -> None:
    db = tmp_path / "jarvis.db"
    _say(JarvisRepository(db), "remind me to stretch in 10 minutes")

    reopened = JarvisRepository(db)
    assert take_due_announcement(reopened, now=NOW + 599) is None
    spoken = take_due_announcement(reopened, now=NOW + 600 + 7200)
    assert spoken == "Reminder, sir: stretch. It was due 2 hours ago."


def test_announced_twice_then_hud_only(repo: JarvisRepository) -> None:
    _say(repo, "set a timer for 10 minutes")
    assert take_due_announcement(repo, now=NOW + 600) == "Your 10 minute timer is done, sir."
    assert timer_snapshot(repo)[0]["state"] == "ringing"
    assert take_due_announcement(repo, now=NOW + 659) is None
    assert take_due_announcement(repo, now=NOW + 660) == "Your 10 minute timer is done, sir."
    assert take_due_announcement(repo, now=NOW + 99999) is None
    assert timer_snapshot(repo)[0]["state"] == "missed"

    assert repo.delete_answered_timers() == 0  # Using Jarvis does not hide a missed timer
    assert repo.delete_answered_timers(include_missed=True) == 1


def test_snooze_restarts_the_timer_that_rang(repo: JarvisRepository) -> None:
    _say(repo, "set a timer for 10 minutes")
    _say(repo, "set a timer for 2 hours")
    take_due_announcement(repo, now=NOW + 600)
    assert _say(repo, "snooze", NOW + 610)["message"] == "Snoozed for 5 minutes, sir."
    assert repo.delete_answered_timers() == 0
    assert take_due_announcement(repo, now=NOW + 610 + 300) is not None


def test_router_runs_timers_locally_and_logs_no_label(repo: JarvisRepository) -> None:
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    match = router.route("Remind me to buy milk and eggs in 1 hour and 30 minutes")
    assert match is not None and match.tool_name == "timers"
    assert match.result["status"] == "ok"
    row = repo.list_recent_tool_calls(limit=1)[0]
    assert (row["tool"], row["action"], row["risk"]) == ("timers", "set", "reversible")
    assert "milk" not in str(row)


def test_hud_receives_and_dismisses_timers(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DB_PATH", str(repo.db_path))
    _say(repo, "set a pasta timer for 10 minutes")
    take_due_announcement(repo, now=NOW + 600)
    take_due_announcement(repo, now=NOW + 660)
    app = create_daemon_app(
        broadcaster=HudEventBroadcaster(),
        repository=repo,
        settings=load_settings(env_path=tmp_path / "none.env"),
    )
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        for _ in range(2):
            ws.receive_json()
        timers = ws.receive_json()["timers"]
        assert [(t["name"], t["state"]) for t in timers] == [("pasta timer", "missed")]
        ws.send_json({"type": "dismiss_timers"})
        assert ws.receive_json()["timers"] == []


class _Loop:
    """Runs the real voice loop with a fake mic, wake word, STT and TTS."""

    def __init__(
        self,
        repo: JarvisRepository,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        wakes: list[str],
        replies: list[str],
        tts_error: bool = False,
    ) -> None:
        self.events: list[str] = []
        self.media: list[tuple[str, int]] = []
        self.hud = HudEventBroadcaster()
        loop = self

        class _Stream:
            def __init__(self, **_kw: Any) -> None: ...
            def start(self) -> None: ...
            def stop(self) -> None: ...
            def mute_input(self) -> None: ...
            def unmute_input(self) -> None: ...

        class _Wake:
            engine_name = "fake"

            def __init__(self, *_a: Any, **_kw: Any) -> None: ...

            def wait_for_wake_word(self, stop_check: Any, **_kw: Any) -> bool:
                """"timer" waits for a due timer, "wake" hears the wake word, then stops."""
                step = wakes.pop(0) if wakes else "stop"
                if step == "timer":
                    deadline = time.monotonic() + 5
                    while not stop_check():
                        assert time.monotonic() < deadline, "Timer never came due"
                        time.sleep(0.01)
                    return False
                if step == "stop":
                    loop.hud.stop_event.set()
                return step == "wake"

            def capture_utterance(self, play_chime: bool = True, **_kw: Any) -> np.ndarray:
                loop.events.append("listen")
                loop.heard = replies.pop(0) if replies else ""
                return np.ones(10 if loop.heard else 0, dtype=np.float32)

            def close(self) -> None: ...

        class _TTS:
            free_tier_limit = 1

            def warmup(self) -> None: ...

            def speak(self, text: str, **_kw: Any) -> Any:
                loop.events.append(text)
                if tts_error:
                    raise RuntimeError("offline")
                return SimpleNamespace(
                    chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0
                )

        fake_sd = SimpleNamespace(
            PortAudioError=type("PortAudioError", (Exception,), {}),
            default=SimpleNamespace(device=(0, 0)),
            query_devices=lambda *a, **k: {"name": "Fake"},
        )
        monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
        monkeypatch.setattr(main_mod, "SingleAudioStream", _Stream)
        monkeypatch.setattr(main_mod, "WakeWordSession", _Wake)
        monkeypatch.setattr(
            main_mod,
            "SpeechToText",
            lambda **_kw: SimpleNamespace(
                warmup=lambda: None, transcribe=lambda _audio: (loop.heard, 1.0)
            ),
        )
        monkeypatch.setattr(main_mod, "play_timer_chime", lambda: loop.events.append("chime"))
        self.exit_code = main_mod.run_voice_loop(
            settings=load_settings(env_path=tmp_path / "none.env"),
            repo=repo,
            brain=SimpleNamespace(),  # type: ignore[arg-type]
            tts=_TTS(),  # type: ignore[arg-type]
            fast_path=FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate()),
            hud=self.hud,
            media_hush=SimpleNamespace(  # type: ignore[arg-type]
                hush=lambda: loop.media.append(("hush", len(loop.events))),
                release=lambda: loop.media.append(("release", len(loop.events))),
            ),
        )


def _add_due(repo: JarvisRepository) -> None:
    repo.add_timer(label="pasta", is_reminder=False, duration_s=60, due_at=time.time() - 1)


SPOKEN = "Your pasta timer is done, sir."


def test_due_timer_waits_for_the_current_turn_to_finish(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)  # Already due while the user is mid-command
    loop = _Loop(
        repo, tmp_path, monkeypatch, wakes=["wake", "timer"], replies=["how long is left"]
    )
    # Command, its reply and the follow-up window all finish before the timer speaks.
    assert loop.events[0] == "listen"
    assert "has finished" in loop.events[1]
    assert loop.events[2:5] == ["listen", "chime", SPOKEN]


def test_media_stays_quiet_until_standby(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)
    loop = _Loop(
        repo, tmp_path, monkeypatch, wakes=["wake", "timer"], replies=["how long is left"]
    )
    assert loop.events[2] == "listen"  # The follow-up window is part of the first turn
    end = len(loop.events)
    assert loop.media[:5] == [
        ("release", 0), ("hush", 0), ("release", 3), ("hush", 3), ("release", end)
    ]  # fmt: skip


def test_playing_media_ends_the_conversation_so_it_starts_at_once(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "backend.router.fast_path.control_media_focus",
        lambda action: make_result("ok", f"media_{action}", action),
    )
    loop = _Loop(
        repo, tmp_path, monkeypatch, wakes=["wake"], replies=["pause the media", "play the media"]
    )
    # Pausing still listens for a reply; playing goes straight to standby
    assert loop.events == ["listen", "pause", "listen", "play"]
    assert loop.media[1:3] == [("hush", 0), ("release", 4)]


def test_unanswered_timer_repeats_once(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("backend.system_tools.timers.REPEAT_AFTER_SECONDS", 0)
    _add_due(repo)
    loop = _Loop(repo, tmp_path, monkeypatch, wakes=["timer", "timer"], replies=[])
    assert loop.events == ["chime", SPOKEN, "listen"] * 2
    assert timer_snapshot(repo)[0]["state"] == "missed"


@pytest.mark.parametrize("reply", ["Okay.", "Thank you."])
def test_an_acknowledgement_finishes_the_timer(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    _add_due(repo)
    _Loop(repo, tmp_path, monkeypatch, wakes=["timer"], replies=[reply])
    assert repo.list_timers() == []


def test_another_reply_stops_the_repeat_but_keeps_the_timer(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)
    _Loop(repo, tmp_path, monkeypatch, wakes=["timer"], replies=["how long is left"])
    assert timer_snapshot(repo)[0]["state"] == "missed"
    assert repo.list_due_timers(time.time() + 3600) == []


def test_waking_jarvis_later_stops_the_repeat_but_keeps_the_timer(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)
    _Loop(repo, tmp_path, monkeypatch, wakes=["timer", "wake"], replies=[])
    assert timer_snapshot(repo)[0]["state"] == "missed"


def test_snooze_picks_the_finished_timer_over_a_running_one(repo: JarvisRepository) -> None:
    _add_due(repo)
    take_due_announcement(repo)
    repo.silence_answered_timers()
    repo.add_timer(label="tea", is_reminder=False, duration_s=600, due_at=time.time() + 600)
    run_timer_command(repo, TimerCommand("snooze", 60))
    left = {row["label"]: row["due_at"] - time.time() for row in repo.list_timers()}
    assert left["pasta"] == pytest.approx(60, abs=2) and left["tea"] == pytest.approx(600, abs=2)


@pytest.mark.parametrize(
    ("spoken", "minutes"),
    [
        ("Set one timer for 10 minutes and one time for 5 minutes.", [5, 10]),
        ("set a timer for 10 minutes and one for 5 minutes", [5, 10]),
        ("set a timer for 10 minutes and another timer for 5 minutes", [5, 10]),
        ("set two timers for 10 minutes and 5 minutes", [5, 10]),
        ("set a timer for 1 hour and 30 minutes", [90]),
        ("set a timer for 1 hour and 30 minutes and another for 5 minutes", [5, 90]),
        ("set a timer for 5 minutes and a 10 minute timer", [5, 10]),
    ],
)
def test_two_timers_in_one_sentence(
    repo: JarvisRepository, spoken: str, minutes: list[int]
) -> None:
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    match = router.route(spoken)
    assert match is not None and match.result["status"] == "ok"
    assert [row["duration_s"] // 60 for row in repo.list_timers()] == minutes


def test_two_timers_are_set_together_or_not_at_all(repo: JarvisRepository) -> None:
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    match = router.route("set a timer for 10 minutes and one for 30 hours")
    assert match is not None and match.result["status"] == "error"
    assert repo.list_timers() == []
    assert router.route("set a timer for 10 minutes and open notepad") is None


def test_snooze_reply_keeps_the_timer(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)
    _Loop(repo, tmp_path, monkeypatch, wakes=["timer"], replies=["snooze for 10 minutes"])
    assert timer_snapshot(repo)[0]["state"] == "running"


def test_failed_speech_does_not_ring_forever_or_store_the_reminder(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_due(repo)
    loop = _Loop(repo, tmp_path, monkeypatch, wakes=["timer"], replies=[], tts_error=True)
    assert loop.exit_code == 0
    assert loop.events.count(SPOKEN) == 1
    assert timer_snapshot(repo)[0]["state"] == "ringing"
    row = repo.list_recent_interactions(limit=1)[0]
    assert row["status"] == "error" and "pasta" not in str(row)
