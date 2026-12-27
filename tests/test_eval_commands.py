"""Runs every sentence in eval_commands.yaml through Jarvis and reports accuracy per category."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest
import yaml

from backend.db.repository import JarvisRepository
from backend.main import is_dismissal_or_noise, process_transcript
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.system_tools.apps import resolve_app_spec
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.routines import load_routines
from backend.system_tools.watch import ScreenWatch
from backend.system_tools.window_picture import Window

HERE = Path(__file__).parent
EVALUATION = yaml.safe_load((HERE / "eval_commands.yaml").read_text(encoding="utf-8"))
CASES: dict[str, list[dict[str, Any]]] = EVALUATION["cases"]


def _changed_fields(command: Any) -> dict[str, Any]:
    """Return a command's arguments that are not left at their defaults."""
    found: dict[str, Any] = {}
    for field in fields(command):
        value = getattr(command, field.name)
        if field.name == "selector":
            found |= _changed_fields(value)
        elif field.name != "action" and value:
            found[field.name] = value
    return found


class _Jarvis:
    """The real routing code with the AI, speech and every action replaced by recordings."""

    free_tier_limit = 1_000_000
    timeout_s = 5.0

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = JarvisRepository(folder / "jarvis.db")
        self.repo.add_note("note", "a made-up note")
        self.repo.replace_chrome_profiles({"personal": "Default", "work": "Profile 1"})
        self.gate = ConfirmationGate()
        self.router = FastPathRouter(
            repository=self.repo,
            confirmation_gate=self.gate,
            routines=load_routines(HERE.parent / "data" / "routines.example.json", ["jarvis"]),
        )
        self.router.watch = ScreenWatch(lambda *_a: None, pictures_left=lambda: 1)  # type: ignore[arg-type, return-value]
        self.done: list[dict[str, Any]] = []

        def _record(tool: str, action: str, args: dict[str, Any]) -> dict[str, Any]:
            self.done.append({"tool": tool, "action": action, "args": args})
            return make_result("ok", tool, "Done, sir.")

        def _level(tool: str) -> Any:
            return lambda op, level=None: _record(
                tool, op, {} if level is None else {"level": level}
            )

        fakes: dict[str, Any] = {
            "control_volume": _level("volume"),
            "control_brightness": _level("brightness"),
            "control_media_focus": lambda action: _record("media_focus", action, {}),
            "get_performance_status": lambda metric: _record("performance", metric, {}),
            "open_workspace": lambda alias, _repo: _record("workspace", "open", {"alias": alias}),
            "manage_app": lambda op, app: _record("apps", op, {"app": app}),
            "run_timer_command": lambda _repo, command: _record(
                "timers", command.action, _changed_fields(command)
            ),
            "run_note_command": lambda _repo, command, **_kw: _record(
                "notes", command.action, _changed_fields(command)
            ),
        }
        fakes["open_chrome"] = lambda _repo, action, what, *, profile, url="": _record(
            "chrome", action, {"what": what} | ({"profile": profile} if profile else {})
        )
        fakes["active_window"] = lambda: Window(1, 1, "A made-up page", "Chrome")
        fakes["read_clipboard"] = lambda: "made-up text"
        for name, fake in fakes.items():
            monkeypatch.setattr(fast_path, name, fake)
        monkeypatch.setattr(
            self.router, "_run_routine", lambda r: _record("routine", "run", {"name": r.name})
        )
        monkeypatch.setattr(
            self.router,
            "_stop_routine",
            lambda key: _record(
                "routine", "stop", {"name": self.router.routines.routines[key].name}
            ),
        )

    # The parts of the AI client and the speech engine that a voice turn uses
    def generate_reply(self, _transcript: str, **_kw: Any) -> Any:
        self.done.append({"route": "model"})
        return SimpleNamespace(
            text="Indeed, sir.", final_status="ok", latency_ms=0.0, cost_inr=0.0, tool_names=(),
            error_message=None, input_tokens=0, output_tokens=0, thought_tokens=0,
        )

    def speak(self, _text: str, **_kw: Any) -> Any:
        return SimpleNamespace(
            first_audio_ms=0.0, cost_inr=0.0, chars_used=0, free_tier_remaining=0, interrupted=False
        )

    def hear(self, transcript: str) -> dict[str, Any]:
        """Handle one sentence as the voice loop does, and describe what happened."""
        self.done.clear()
        self.gate.clear()
        self.router.forget_question()
        if is_dismissal_or_noise(transcript) == (True, "noise"):
            return {"route": "none"}
        process_transcript(
            transcript=transcript, stt_ms=0.0, wake_label="test", repo=self.repo,
            brain=self, tts=self, fast_path=self.router,  # type: ignore[arg-type]
        )
        if pending := self.gate.get_active():
            assert self.done == [], "A destructive action ran before the user said yes"
            names = {"app_name": "app", "area": "area", "what": "what"}
            args = {names[key]: pending.kwargs[key] for key in names if key in pending.kwargs}
            action = pending.risk_action or pending.action
            return {"tool": pending.tool_name, "action": action, "args": args, "asks": True}
        if not self.done:
            last = self.repo.list_recent_interactions(limit=1)[0]
            return {"route": "standby"} if last["tool_name"] == "dismissal" else {"route": "local"}
        return self.done[0] if len(self.done) == 1 else {"several": list(self.done)}


def _comparable(outcome: dict[str, Any]) -> dict[str, Any]:
    """Fill in defaults, and treat an app's different names as the same app."""
    if "tool" not in outcome:
        return outcome
    args = dict(outcome.get("args", {}))
    if "app" in args:
        spec = resolve_app_spec(args["app"])
        args["app"] = spec.canonical if spec else args["app"]
    return {**{k: outcome.get(k) for k in ("tool", "action", "asks")}, "args": args}


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """Return what went wrong in each category, as one line per wrong sentence."""
    wrong: dict[str, list[str]] = {}
    with pytest.MonkeyPatch.context() as monkeypatch:
        jarvis = _Jarvis(tmp_path_factory.mktemp("eval"), monkeypatch)
        for category, cases in CASES.items():
            wrong[category] = []
            for case in cases:
                expected = {key: value for key, value in case.items() if key != "say"}
                got = jarvis.hear(case["say"])
                if _comparable(got) != _comparable(expected):
                    wrong[category].append(f"{case['say']!r}: expected {expected}, got {got}")
    return wrong


def test_the_set_is_large_and_every_category_has_a_minimum() -> None:
    sentences = [case["say"] for cases in CASES.values() for case in cases]
    assert len(sentences) >= 60
    assert len(sentences) == len(set(sentences))
    assert set(CASES) == set(EVALUATION["minimum_accuracy"])


@pytest.mark.parametrize("category", CASES)
def test_accuracy(
    category: str, results: dict[str, list[str]], record_property: Callable[[str, object], None]
) -> None:
    total = len(CASES[category])
    correct = total - len(results[category])
    record_property("accuracy", f"{category}: {correct}/{total}")
    problems = "\n  ".join(results[category])
    assert correct / total >= EVALUATION["minimum_accuracy"][category], (
        f"{category}: {correct}/{total} correct\n  {problems}"
    )
