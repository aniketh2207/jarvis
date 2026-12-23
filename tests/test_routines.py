"""Tests for routines: the file, spoken commands, and confirmation inside a routine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.db.repository import JarvisRepository
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.risk import ACTION_RISKS
from backend.system_tools.routines import (
    _ALLOWED_ACTIONS,
    RoutineBook,
    RoutineStep,
    load_routines,
)

EXAMPLE = Path(__file__).parent.parent / "data" / "routines.example.json"
VOLUME = {"tool": "volume", "action": "set", "level": 30}
CLOSE_CHROME = {"tool": "apps", "action": "close", "target": "Google Chrome"}
LOCK = {"tool": "media_focus", "action": "lock_screen"}


def _load(tmp_path: Path, routines: Any) -> RoutineBook:
    path = tmp_path / "routines.json"
    path.write_text(json.dumps({"routines": routines}), encoding="utf-8-sig")
    return load_routines(path, ["jarvis"])


class _Jarvis:
    """The real router with every action on the PC replaced by a recording."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, routines: Any) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.gate = ConfirmationGate()
        book = _load(tmp_path, routines)
        assert book.errors == ()
        self.router = FastPathRouter(
            repository=self.repo, confirmation_gate=self.gate, routines=book
        )
        self.calls: list[tuple[Any, ...]] = []
        self.failing: set[str] = set()

        self.levels: dict[str, Any] = {"volume_percent": 50, "muted": False, "brightness_percent": 80}

        def _fake(tool: str) -> Any:
            def _record(*args: Any, **kwargs: Any) -> dict[str, Any]:
                if args[0] == "get":
                    return make_result("ok", tool, "Level.", self.levels)
                if args[0] == "set":
                    self.levels[f"{tool}_percent"] = kwargs["level"]
                if args[0] in ("mute", "unmute"):
                    self.levels["muted"] = args[0] == "mute"
                values = [a for a in args if isinstance(a, (str, int))]
                values += [kwargs["level"]] if kwargs.get("level") is not None else []
                self.calls.append((tool, *values))
                return make_result("error" if tool in self.failing else "ok", tool, "Done, sir.")

            return _record

        for name, tool in {
            "control_volume": "volume",
            "control_brightness": "brightness",
            "control_media_focus": "media",
            "open_workspace": "workspace",
            "manage_app": "apps",
        }.items():
            monkeypatch.setattr(fast_path, name, _fake(tool))

    def say(self, transcript: str) -> str:
        match = self.router.route(transcript)
        assert match is not None
        return str(match.result["message"])


def test_example_file_is_valid() -> None:
    book = load_routines(EXAMPLE, ["jarvis"])
    assert book.errors == ()
    assert list(book.routines) == ["study", "wind down"]


def test_missing_file_means_no_routines(tmp_path: Path) -> None:
    assert load_routines(tmp_path / "none.json", []) == RoutineBook()


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("mute", "it must look like"),
        ({"tool": "shell", "action": "run"}, 'unknown tool "shell"'),
        ({"tool": "volume", "action": "get"}, 'unknown volume action "get"'),
        ({"tool": "volume", "action": "set"}, '"level" from 0 to 100'),
        ({"tool": "volume", "action": "set", "level": 101}, '"level" from 0 to 100'),
        ({"tool": "volume", "action": "set", "level": True}, '"level" from 0 to 100'),
        ({"tool": "volume", "action": "mute", "level": 5}, '"level" does not belong'),
        ({"tool": "workspace", "action": "open", "target": "college"}, "registered: jarvis"),
        ({"tool": "apps", "action": "open", "target": "regedit"}, 'unknown app "regedit"'),
        ({**CLOSE_CHROME, "confirmed": True}, '"confirmed" does not belong'),
    ],
)
def test_a_bad_step_is_explained_and_only_its_routine_is_skipped(
    tmp_path: Path, step: Any, expected: str
) -> None:
    book = _load(tmp_path, {"broken": [VOLUME, step], "good": [VOLUME]})
    assert list(book.routines) == ["good"]
    assert len(book.errors) == 1
    assert 'Routine "broken": step 2: ' in book.errors[0] and expected in book.errors[0]


@pytest.mark.parametrize(
    ("routines", "expected"),
    [
        ({"study": []}, "1 to 20 steps"),
        ({"study": [VOLUME] * 21}, "1 to 20 steps"),
        ({"study mode": [VOLUME], "Study routine": [VOLUME]}, "too close to"),
        ({"chrome": [VOLUME]}, "also an app name"),
        ({" ": [VOLUME]}, "name is empty"),
        ([], 'top-level "routines"'),
    ],
)
def test_bad_routines_are_explained(tmp_path: Path, routines: Any, expected: str) -> None:
    assert expected in _load(tmp_path, routines).errors[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("{oops", "could not be read"), ('{"routines": {"a": [], "a": []}}', '"a" appears twice')],
)
def test_unreadable_file_is_explained(tmp_path: Path, text: str, expected: str) -> None:
    path = tmp_path / "routines.json"
    path.write_text(text, encoding="utf-8")
    assert expected in load_routines(path, []).errors[0]


def test_every_allowed_step_can_be_described() -> None:
    targets = {"apps": "chrome", "workspace": "jarvis"}
    for tool, actions in _ALLOWED_ACTIONS.items():
        for action in actions:
            assert (tool, action) in ACTION_RISKS
            step = RoutineStep(tool, action, targets.get(tool))
            assert step.describe(ok=True) and step.describe(ok=False).startswith("couldn't ")


@pytest.mark.parametrize(
    "spoken",
    ["Run study mode.", "Start my study routine", "Hey Jarvis, start study mode please"],
)
def test_run_a_routine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spoken: str) -> None:
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["routines"]
    jarvis = _Jarvis(tmp_path, monkeypatch, example)
    assert jarvis.say(spoken) == (
        "Study mode: opened the jarvis workspace, set the volume to 30, "
        "set the brightness to 60, and started the media."
    )
    assert jarvis.calls == [
        ("workspace", "jarvis"),
        ("volume", "set", 30),
        ("brightness", "set", 60),
        ("media", "play"),
    ]
    logged = [row["action"] for row in jarvis.repo.list_recent_tool_calls(10)]
    assert sorted(logged) == ["get", "get", "open", "play", "set", "set"]


def test_a_failed_step_is_reported_and_the_rest_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brightness = {"tool": "brightness", "action": "set", "level": 60}
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study": [brightness, VOLUME]})
    jarvis.failing.add("brightness")
    match = jarvis.router.route("run study mode")
    assert match is not None and match.result["status"] == "ok"  # The HUD stays calm
    assert match.result["message"] == (
        "Study: couldn't set the brightness to 60 and set the volume to 30."
    )


def test_a_routine_that_fails_completely_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study": [VOLUME]})
    jarvis.failing.add("volume")
    match = jarvis.router.route("run study mode")
    assert match is not None and match.result["status"] == "error"


@pytest.mark.parametrize(
    "spoken",
    [
        "Hey Jarvis, switch off study mode.",
        "turn study mode off",
        "stop my study routine",
        "switch of steady mode",
    ],
)
def test_switching_a_routine_off_restores_levels_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spoken: str
) -> None:
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["routines"]
    jarvis = _Jarvis(tmp_path, monkeypatch, example)
    jarvis.levels["muted"] = True
    jarvis.say("run study mode")
    jarvis.say("run study mode")  # Twice must not lose the original levels
    jarvis.calls.clear()
    assert jarvis.say(spoken) == (
        "Study mode is off, sir. I put the volume to 50 and the brightness to 80 again."
    )
    assert jarvis.levels == {"volume_percent": 50, "muted": True, "brightness_percent": 80}
    assert {call[0] for call in jarvis.calls} == {"volume", "brightness"}
    assert jarvis.say(spoken) == "Study mode isn't on, sir."


def test_a_later_start_remembers_the_new_levels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study": [VOLUME]})
    jarvis.say("run study mode")
    jarvis.levels["volume_percent"] = 70  # Changed by hand, long after studying
    jarvis.say("run study mode")
    jarvis.say("switch off study mode")
    assert jarvis.levels["volume_percent"] == 70


def test_destructive_steps_each_wait_for_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"rest and relax": [VOLUME, CLOSE_CHROME, VOLUME, LOCK]})
    assert jarvis.say("start rest and relax") == (
        "Rest and relax: set the volume to 30. Close Chrome? Yes or no."
    )
    assert jarvis.calls == [("volume", "set", 30)]
    assert jarvis.say("yes") == (
        "Rest and relax: closed Google Chrome and set the volume to 30. "
        "Lock the screen? Yes or no."
    )
    assert ("media", "lock_screen") not in jarvis.calls
    assert jarvis.say("yes") == "Rest and relax: locked the screen."
    assert [c[0] for c in jarvis.calls] == ["volume", "apps", "volume", "media"]
    assert jarvis.gate.get_active() is None


@pytest.mark.parametrize("reply", ["no", "", "mute"])
def test_anything_but_yes_stops_the_routine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"night": [CLOSE_CHROME, VOLUME]})
    assert jarvis.say("run night mode") == "Close Chrome? Yes or no."
    message = jarvis.say(reply)
    if reply != "mute":
        assert message == "Cancelled, sir, along with the rest of night."
    assert jarvis.router.route("yes") is None  # Nothing is left to approve
    assert jarvis.calls == ([("volume", "mute")] if reply == "mute" else [])


def test_a_later_yes_does_not_resume_an_abandoned_routine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"night": [CLOSE_CHROME, VOLUME]})
    jarvis.say("run night mode")
    assert jarvis.say("lock the screen") == "Lock the screen? Yes or no."
    jarvis.say("yes")
    assert jarvis.calls == [("media", "lock_screen")]


def test_a_routine_can_replace_a_waiting_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"night": [CLOSE_CHROME, VOLUME]})
    jarvis.say("lock the screen")
    assert jarvis.say("run night mode") == "Close Chrome? Yes or no."
    jarvis.say("yes")
    assert [c[0] for c in jarvis.calls] == ["apps", "volume"]


@pytest.mark.parametrize(
    ("heard", "name"),
    [
        ("Run steady mode.", "Study mode"),
        ("start my steady routine", "Study mode"),
        ("run study more", "Study mode"),
        ("Run, win down.", "Wind down"),
        ("wind down", "Wind down"),
    ],
)
def test_misheard_routine_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, heard: str, name: str
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study mode": [VOLUME], "wind down": [VOLUME]})
    assert jarvis.say(heard) == f"{name}: set the volume to 30."


@pytest.mark.parametrize("spoken", ["study", "start dark mode", "run the numbers", "start a story"])
def test_other_words_do_not_start_a_routine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spoken: str
) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study mode": [VOLUME], "wind down": [VOLUME]})
    assert jarvis.router.route(spoken) is None
    assert jarvis.calls == []


def test_list_and_unknown_routines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    jarvis = _Jarvis(tmp_path, monkeypatch, {"study mode": [VOLUME], "night": [VOLUME]})
    assert jarvis.say("what routines do I have?") == "Your routines: study mode and night."
    assert jarvis.say("start my gym routine") == "I don't have a gym routine, sir."
    # These are not routines, so they go to the model
    for spoken in ("start airplane mode", "run study mode and open notepad"):
        assert jarvis.router.route(spoken) is None

    jarvis.router.routines = RoutineBook(errors=("Routine broken",))
    assert "has mistakes" in jarvis.say("run my broken routine")
