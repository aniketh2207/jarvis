"""Tests for Watch Mode: permission, when a picture is sent, pausing, stopping and the limits."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.vertex_client import VertexBrainClient
from backend.daemon import HudEventBroadcaster
from backend.db.repository import JarvisRepository
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.router.watch_commands import parse_watch_control, parse_watch_start
from backend.system_tools import watch as watch_module
from backend.system_tools.contracts import ConfirmationGate
from backend.system_tools.watch import ScreenWatch, WatchAnswer, is_different
from backend.system_tools.window_picture import Window, is_covered, is_same_page
from tests.test_timers import _Loop

WINDOW = Window(handle=1, pid=2, title="A made-up page", app="Chrome")
PAGE = np.full((400, 600, 3), 200, dtype=np.uint8)
PAGE[::2, ::2] = 100


def _page(change: int) -> np.ndarray:
    """Return the page with one word-sized spot that depends on `change`."""
    page = PAGE.copy()
    page[100:120, 100:180] = change
    return page


class _Watched:
    """A watch without its thread, whose clock, window and model the test controls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seconds = 1000.0
        self.state = "ok"
        self.pixels: np.ndarray | None = _page(0)
        self.locked = False
        self.left = 60
        self.answer: WatchAnswer | Exception = WatchAnswer(False, "it is at 45 percent")
        self.asked: list[tuple[str, str]] = []
        self.hud: list[bool] = []
        monkeypatch.setattr(watch_module, "check_window", lambda _window: self.state)
        monkeypatch.setattr(watch_module, "window_pixels", lambda _window: self.pixels)
        monkeypatch.setattr(watch_module, "is_locked", lambda: self.locked)
        monkeypatch.setattr(watch_module.ScreenWatch, "_run", lambda *_a: None)
        self.watch = ScreenWatch(
            self._look, pictures_left=lambda: self.left, clock=lambda: self.seconds
        )
        self.watch.on_change = self.hud.append
        self.watch.start(WINDOW, "it is done", "Watch my screen until it is done")
        self.current = self.watch._current

    def _look(self, request: str, png: bytes, note: str) -> WatchAnswer:
        assert png.startswith(b"\x89PNG")
        self.asked.append((request, note))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def after(self, seconds: float) -> str | None:
        """Let time pass and check once, then return what Jarvis would say."""
        self.seconds += seconds
        assert self.current is not None
        if not self.current.over.is_set():
            try:
                self.watch.check(self.current)
            except Exception:
                self.watch._failed(self.current)
        return self.watch.take()


@pytest.fixture
def watched(monkeypatch: pytest.MonkeyPatch) -> _Watched:
    return _Watched(monkeypatch)


def test_a_picture_is_sent_only_after_a_change_and_not_too_often(watched: _Watched) -> None:
    assert watched.after(0) is None and len(watched.asked) == 1
    watched.after(60)
    assert len(watched.asked) == 1  # Nothing changed
    watched.pixels = _page(90)
    watched.after(5)
    assert len(watched.asked) == 2
    watched.pixels = _page(250)
    watched.after(5)
    assert len(watched.asked) == 2  # Less than 30 seconds ago
    watched.after(25)
    assert len(watched.asked) == 3
    request = "Watch my screen until it is done"
    assert watched.asked[0] == (request, "") and watched.asked[2] == (request, "it is at 45 percent")


def test_a_blinking_cursor_does_not_keep_sending(watched: _Watched) -> None:
    for turn in range(10):
        watched.pixels = _page(0 if turn % 2 else 250)
        watched.after(30)
    assert len(watched.asked) == 2


def test_it_speaks_once_when_seen_and_then_stops(watched: _Watched) -> None:
    watched.after(0)
    watched.answer = WatchAnswer(True, "The download is finished, sir.")
    watched.pixels = _page(250)
    assert watched.after(30) == "The download is finished, sir."
    assert watched.watch.describe() is None and watched.hud == [True, False]
    assert watched.after(30) is None


def test_another_tab_is_never_sent_and_is_mentioned_once(watched: _Watched) -> None:
    watched.after(0)
    watched.state, watched.pixels = "other_page", _page(250)
    assert watched.after(5) is None  # Perhaps only a quick look
    assert str(watched.after(5)).startswith("I've paused, sir. That page isn't showing")
    assert watched.after(60) is None and len(watched.asked) == 1
    assert "I've paused" in str(watched.watch.describe())

    watched.state = "ok"
    watched.after(5)
    assert len(watched.asked) == 2  # Checked straight away when it is back
    watched.state = "other_page"
    watched.after(5)
    watched.state, watched.pixels = "ok", _page(90)
    watched.after(5)
    assert len(watched.asked) == 2  # But never sooner than 30 seconds after the last one
    watched.state = "other_page"
    assert [watched.after(5) for _ in range(3)] == [None] * 3


def test_a_tab_opened_while_the_picture_is_taken_is_not_sent(
    watched: _Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = iter(["ok", "other_page"])
    monkeypatch.setattr(watch_module, "check_window", lambda _window: next(states))
    watched.after(0)
    assert watched.asked == []


def test_an_outdated_pause_is_not_spoken(watched: _Watched) -> None:
    watched.state = "hidden"
    for _ in range(2):
        watched.watch.check(watched.current)  # type: ignore[arg-type]
    assert watched.watch.poll()
    watched.state = "ok"
    assert watched.after(5) is None


def test_nothing_is_sent_while_the_pc_is_locked(watched: _Watched) -> None:
    watched.locked = True
    assert [watched.after(5) for _ in range(4)] == [None] * 4
    assert watched.asked == []
    watched.locked = False
    watched.after(5)
    assert len(watched.asked) == 1


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"state": "closed"}, "That window was closed, sir"),
        ({"left": 0}, "Today's limit for pictures is used up"),
        ({"seconds": 1000.0 + 30 * 60}, "30 minutes are up"),
    ],
)
def test_it_ends_by_itself_and_says_why(watched: _Watched, change: dict[str, Any], said: str) -> None:
    for name, value in change.items():
        setattr(watched, name, value)
    assert said in str(watched.after(0))
    assert watched.asked == [] and watched.hud == [True, False]


def test_a_blank_picture_pauses(watched: _Watched) -> None:
    watched.pixels = None
    watched.after(0)
    assert "can't get a picture" in str(watched.after(5))


def test_a_failed_request_is_tried_again_then_given_up(watched: _Watched) -> None:
    watched.answer = TimeoutError("slow")
    assert watched.after(0) is None
    assert watched.after(5) is None and len(watched.asked) == 1
    assert watched.after(30) is None and len(watched.asked) == 2
    assert "Something kept going wrong" in str(watched.after(30))


def test_an_answer_that_comes_after_stop_is_dropped(watched: _Watched) -> None:
    def _slow(*_args: Any) -> WatchAnswer:
        watched.watch.stop()
        return WatchAnswer(True, "Too late, sir.")

    watched.watch._look_for = _slow
    assert watched.after(0) is None and watched.hud == [True, False]


def test_the_thread_checks_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch_module, "CHECK_EVERY_S", 0.01)
    monkeypatch.setattr(watch_module, "check_window", lambda _window: "ok")
    monkeypatch.setattr(watch_module, "window_pixels", lambda _window: PAGE)
    monkeypatch.setattr(watch_module, "is_locked", lambda: False)
    watch = ScreenWatch(lambda *_a: WatchAnswer(True, "Done, sir."), pictures_left=lambda: 1)
    watch.start(WINDOW, "it", "it")
    deadline = time.monotonic() + 5
    while not watch.poll():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert watch.take() == "Done, sir." and not watch.stop()


def test_large_windows_are_shrunk() -> None:
    small = watch_module._shrink(np.full((2000, 3200, 3), 130, dtype=np.uint8))
    assert small.shape == (1000, 1600, 3) and (small == 130).all()
    odd = watch_module._shrink(np.full((1111, 2345, 3), 77, dtype=np.uint8))
    assert max(odd.shape) == 1600 and (odd == 77).all()


def test_is_different() -> None:
    gray = PAGE[:, :, 0]
    assert not is_different(gray, gray)
    assert is_different(gray, _page(0)[:, :, 0])
    assert is_different(gray, gray[:300])
    digit = gray.copy()
    digit[50:56, 50:52] += 60  # As small as one digit changing
    assert is_different(gray, digit)
    assert not is_different(gray, np.clip(gray.astype(int) + 2, 0, 255).astype(np.uint8))


@pytest.mark.parametrize(
    ("before", "now", "same"),
    [
        ("Building 45%", "Building 46%", True),
        ("Inbox - Mail", "(2) Inbox - Mail", True),
        ("● main.py - Editor", "main.py - Editor", True),
        ("Building...", "Build passed", False),
        ("Inbox - Mail", "My Bank", False),
        ("Привет", "Пока", False),
        ("2048", "1337", False),
        ("Statement 2023-01.pdf", "Statement 2024-07.pdf", False),
        ("Ticket #4411", "Ticket #87", False),
    ],
)
def test_is_same_page(before: str, now: str, same: bool) -> None:
    assert is_same_page(before, now) is same


@pytest.mark.parametrize(
    ("in_front", "covered"),
    [
        ([], False),
        ([(0, 0, 1000, 800)], True),
        ([(0, 0, 940, 800)], False),  # A strip on the right still shows
        ([(0, 0, 500, 800), (500, 0, 1000, 800)], True),  # Two windows side by side
        ([(200, 200, 400, 400)], False),
        ([(0, 0, 998, 800)], True),  # Two pixels are not enough
    ],
)
def test_is_covered(in_front: list[tuple[int, int, int, int]], covered: bool) -> None:
    assert is_covered((100, 100, 1000, 700), [(0, 0, 1920, 1080)], in_front) is covered


def test_a_window_off_the_screen_is_covered() -> None:
    assert is_covered((2000, 0, 2500, 500), [(0, 0, 1920, 1080)], [])


@pytest.mark.parametrize(
    ("spoken", "what"),
    [
        ("Watch my screen and tell me when the download finishes.", "the download finishes"),
        ("Hey Jarvis, keep an eye on this window and let me know once it's done, please.", "it's done"),
        ("Start watch mode and alert me if the build fails", "the build fails"),
        ("Watch this download and tell me when it is done", "it is done"),
        ("Watch my screen for a new email", "a new email"),
        ("Watch my screen, tell me when the download finishes.", "the download finishes"),
        ("I want you to watch my screen. Let me know when it's done.", "it's done"),
        ("Watch my screen while I'm away and tell me when the build is done", "the build is done"),
        ("Start watching and tell me when it finishes", "it finishes"),
        ("Watch my screen until 5 pm and tell me when the build fails", "the build fails"),
        ("Watch my screen for me", ""),
        ("Enter watch mode", ""),
        ("Watch my screen for 10 minutes", ""),
        ("Turn on watch mode", ""),
    ],
)
def test_what_to_look_for(spoken: str, what: str) -> None:
    command = parse_watch_start(spoken)
    assert command is not None and command.what == what


@pytest.mark.parametrize(
    "spoken",
    ["Watch a movie", "Set my watch", "Play watch mode by someone", "Watch this movie",
     "What should I watch tonight?", "Remind me to watch my screen time", "Watch my screen time",
     "Keep an eye on my battery and let me know when it's low",
     "Monitor my CPU usage and tell me when it goes over 90 percent",
     "Keep an eye on the weather and tell me when it rains"],
)
def test_other_watching_is_left_alone(spoken: str) -> None:
    assert parse_watch_start(spoken) is None
    assert parse_watch_control(normalize_transcript(spoken)) is None


@pytest.mark.parametrize(
    "spoken",
    ["Stop watch mode", "Stopwatch mode.", "Stop watching my screen", "Turn off watch mode",
     "Turn watch mode off", "You can stop watching now", "Don't watch my screen anymore"],
)
def test_ways_to_stop(spoken: str) -> None:
    command = parse_watch_control(normalize_transcript(spoken))
    assert command is not None and command.action == "stop"


@pytest.mark.parametrize(
    "spoken",
    ["Stop the watch", "Stop watching the download", "Stop monitoring my screen", "Stopped watch mode",
     "Stop looking at my screen", "Stop keeping an eye on my screen", "Stop sending pictures",
     "Stop watching my screen, thank you", "Stop watch mode and play music", "Watch mode off",
     "Stop watch mood"],
)
def test_anything_like_stop_works_while_watching(spoken: str) -> None:
    command = parse_watch_control(normalize_transcript(spoken), is_watching=True)
    assert command is not None and command.action == "stop"


@pytest.mark.parametrize(
    "spoken",
    ["Stop the timer", "Stop the music", "Turn off the monitor", "Close Chrome", "Stop",
     "Don't forget to remind me to watch the match", "Cancel my 5 minute timer"],
)
def test_other_stops_still_work_while_watching(spoken: str) -> None:
    assert parse_watch_control(normalize_transcript(spoken), is_watching=True) is None


class _Jarvis:
    """The real router with a watch that does not run by itself."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.router = FastPathRouter(repository=self.repo, confirmation_gate=ConfirmationGate())
        self.watched = _Watched(monkeypatch)
        self.watched.watch.stop()
        assert self.watched.watch.stop() is False and self.watched.hud == [True, False]
        self.router.watch = self.watched.watch
        self.window: Window | None = WINDOW
        monkeypatch.setattr(fast_path, "active_window", lambda: self.window)

    def say(self, transcript: str) -> str:
        match = self.router.route(transcript)
        return "" if match is None else str(match.result["message"])


@pytest.fixture
def jarvis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Jarvis:
    return _Jarvis(tmp_path, monkeypatch)


ASKS = (
    "I'll watch this Chrome window for 'the download finishes', and send pictures of it to Google "
    "when it changes. Go ahead? Yes or no."
)


def test_permission_is_asked_every_time(jarvis: _Jarvis) -> None:
    watch = jarvis.router.watch
    assert watch is not None
    for _ in range(2):
        assert jarvis.say("Watch my screen and tell me when the download finishes") == ASKS
        assert watch.describe() is None
        assert jarvis.say("yes").startswith("Watching, sir, for up to 30 minutes.")
        status = jarvis.say("Are you still watching?")
        assert status == "I'm watching for 'the download finishes', sir, with 30 minutes left."
        assert jarvis.say("Stop watch mode") == "I've stopped watching, sir."
    assert jarvis.say("Stop watching") == "I wasn't watching, sir."
    assert jarvis.say("What are you watching?") == "I'm not watching anything, sir."


def test_no_means_no(jarvis: _Jarvis) -> None:
    jarvis.say("Watch my screen and tell me when the download finishes")
    assert jarvis.say("no") == "Cancelled, sir."
    assert jarvis.router.watch is not None and jarvis.router.watch.describe() is None


def test_it_asks_what_to_look_for(jarvis: _Jarvis) -> None:
    assert jarvis.say("Start watch mode") == "What should I look for, sir?"
    assert jarvis.say("When the download finishes.") == ASKS
    jarvis.say("yes")
    assert "'the download finishes'" in jarvis.say("are you watching")
    jarvis.say("Start watch mode")
    assert jarvis.say("never mind") == "Very well, sir."
    jarvis.say("Start watch mode")
    assert "'an error message'" in jarvis.say("An error message")
    jarvis.say("Start watch mode")
    assert "'a reply for John'" in jarvis.say("A reply for John")
    jarvis.say("Start watch mode")
    assert "'a new email'" in jarvis.say("Look for a new email.")


def test_yes_go_ahead_counts_as_yes(jarvis: _Jarvis) -> None:
    jarvis.say("Watch my screen until it is done")
    assert jarvis.say("Yes, go ahead.").startswith("Watching, sir")


@pytest.mark.parametrize(
    ("spoken", "reply"),
    [("Stop watch mode", "It is done, sir."), ("Are you still watching?", "It is done, sir."),
     ("Watch my screen until it is done", None)],
)
def test_a_result_is_not_lost_when_the_user_speaks_first(
    jarvis: _Jarvis, spoken: str, reply: str | None
) -> None:
    watch = jarvis.watched.watch
    watch._result = "It is done, sir."
    said = jarvis.say(spoken)
    if reply is not None:
        assert said == reply and not watch.poll()
    else:
        jarvis.say("yes")
        assert watch.is_running and watch.take() == "It is done, sir."


def test_a_new_watch_replaces_the_old_one_only_after_a_yes(jarvis: _Jarvis) -> None:
    jarvis.say("Watch my screen until it is done")
    jarvis.say("yes")
    jarvis.say("Watch my screen for a new message")
    assert "'it is done'" in jarvis.say("are you watching")  # Which also drops the question
    jarvis.say("Watch my screen for a new message")
    jarvis.say("yes")
    assert "'a new message'" in jarvis.say("are you watching")


def test_reasons_it_cannot_start(jarvis: _Jarvis) -> None:
    ask = "Watch my screen until it is done"
    jarvis.window = None
    assert jarvis.say(ask).startswith("Click the window you want me to watch first")
    jarvis.watched.left = 0
    assert "limit for watching is used up" in jarvis.say(ask)
    jarvis.router.screen_questions = False
    assert jarvis.say(ask) == "Looking at the screen is switched off, sir."


def _brain(repo: JarvisRepository, reply: str, requests: list[Any]) -> VertexBrainClient:
    def _generate(**request: Any) -> Any:
        requests.append(request)
        usage = SimpleNamespace(prompt_token_count=1300, candidates_token_count=20)
        return SimpleNamespace(text=reply, usage_metadata=usage)

    return VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=1),
        client=SimpleNamespace(models=SimpleNamespace(generate_content=_generate)),
    )


def test_the_model_request_and_its_own_limit(tmp_path: Path) -> None:
    repo, requests = JarvisRepository(tmp_path / "jarvis.db"), []
    brain = _brain(repo, "NOW: finished\nHAPPENED: YES\nSAY: It is\n done, sir.", requests)
    for _ in range(3):  # More than the daily cap for questions
        assert brain.look_for("Tell me", b"png", "at 45") == WatchAnswer(True, "It is done, sir.")
    picture, words = requests[0]["contents"][0].parts
    assert picture.inline_data.data == b"png"
    assert words.text.startswith("The user asked: Tell me\nThis is a later look.")
    assert 'your note was: "at 45"' in words.text
    assert requests[0]["config"].tools is None
    assert repo.count_watch_pictures_today() == 3 and repo.get_daily_vertex_call_count() == 0
    assert repo.get_telemetry_snapshot()[1] == 0
    assert repo.list_recent_costs(limit=1)[0]["cost_inr"] > 0
    assert brain.memory.get_turns() == []


@pytest.mark.parametrize(
    ("reply", "answer"),
    [
        ("NOW: at 45 percent\nHAPPENED: NO", WatchAnswer(False, "at 45 percent")),
        ("NOW: at 45 percent\nHAPPENED: NO\nSAY:", WatchAnswer(False, "at 45 percent")),
        ("now: it is done\nhappened: yes.", WatchAnswer(True, "it is done")),
    ],
)
def test_reading_the_answer(tmp_path: Path, reply: str, answer: WatchAnswer) -> None:
    brain = _brain(JarvisRepository(tmp_path / "jarvis.db"), reply, [])
    assert brain.look_for("Tell me", b"png", "") == answer


@pytest.mark.parametrize("reply", ["", "YES", "HAPPENED: YES", "The download is done: yes"])
def test_an_unclear_answer_is_a_failure(tmp_path: Path, reply: str) -> None:
    brain = _brain(JarvisRepository(tmp_path / "jarvis.db"), reply, [])
    with pytest.raises(ValueError, match="did not say"):
        brain.look_for("Tell me", b"png", "")


def test_a_picture_without_an_answer_counts_too(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    brain = _brain(repo, "", [])

    def _time_out(**_request: Any) -> Any:
        raise TimeoutError("slow")

    brain._client = SimpleNamespace(models=SimpleNamespace(generate_content=_time_out))
    with pytest.raises(TimeoutError):
        brain.look_for("Tell me", b"png", "")
    assert repo.count_watch_pictures_today() == 1


def test_the_hud_sign_stays_on_between_other_uses(monkeypatch: pytest.MonkeyPatch) -> None:
    hud, shown = HudEventBroadcaster(), []
    monkeypatch.setattr(hud, "_dispatch", lambda payload: shown.append(payload["what"]))
    hud.emit_watching(True)
    hud.emit_private_use("clipboard")
    hud.end_private_use()
    assert hud.state_snapshot()["private_use"] == "watch"
    hud.emit_watching(False)
    assert shown == ["watch", "clipboard", "watch", ""]


def _add_watch(monkeypatch: pytest.MonkeyPatch, message: str) -> ScreenWatch:
    """Give the next router a watch that already has something to say."""
    watch = ScreenWatch(lambda *_a: WatchAnswer(False, ""), pictures_left=lambda: 1)
    watch._result = message
    build = fast_path.FastPathRouter.__init__

    def _with_watch(router: FastPathRouter, **options: Any) -> None:
        build(router, **options)
        router.watch = watch

    monkeypatch.setattr(fast_path.FastPathRouter, "__init__", _with_watch)
    return watch


def test_a_pause_that_ends_just_before_it_is_said_does_not_stop_jarvis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = _add_watch(monkeypatch, "I've paused, sir.")

    def _too_late() -> None:
        watch._result = None

    monkeypatch.setattr(watch, "take", _too_late)
    loop = _Loop(
        JarvisRepository(tmp_path / "jarvis.db"), tmp_path, monkeypatch,
        wakes=["timer", "wake"], replies=["how long is left"],
    )
    assert loop.exit_code == 0 and loop.events[0] == "listen"  # Still there for the next command


def test_it_speaks_on_standby_and_does_not_listen_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    _add_watch(monkeypatch, "It is done, sir.")
    loop = _Loop(repo, tmp_path, monkeypatch, wakes=["wake", "timer"], replies=["how long is left"])
    assert loop.exit_code == 0
    assert loop.events[0] == "listen" and loop.events[2] == "listen"  # Command, then follow-up
    assert loop.events[3:] == ["chime", "It is done, sir."]
    row = repo.list_recent_interactions(limit=1)[0]
    assert (row["raw_transcript"], row["tool_name"]) == ("[watch]", "watch")
