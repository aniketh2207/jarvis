"""Tests for the risk registry, the confirmation checkpoint, and the tool audit log."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from backend.brain import tool_registry
from backend.brain.tool_registry import ToolExecutor, build_gemini_tool_declarations
from backend.db.repository import JarvisRepository
from backend.db.schema import get_connection
from backend.router import fast_path
from backend.router.fast_path import FastPathRouter
from backend.system_tools import risk
from backend.system_tools.apps import ALLOWED_APPS, manage_app
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.risk import ToolRunner, get_risk

ASKS_BEFORE_CLOSING = {"chrome", "edge", "terminal", "notepad"}
DESTRUCTIVE_COMMANDS = ["lock the screen", *(f"close {app}" for app in sorted(ASKS_BEFORE_CLOSING))]


class _Jarvis:
    """Router and model executor sharing one gate, with every OS-level call recorded."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.gate = ConfirmationGate()
        self.router = FastPathRouter(repository=self.repo, confirmation_gate=self.gate)
        self.executor = ToolExecutor(repository=self.repo, confirmation_gate=self.gate)
        self.calls: list[tuple[Any, ...]] = []

        def _record(*args: Any, _python_confirmed: bool = False, **_kwargs: Any) -> dict[str, Any]:
            self.calls.append((*args, _python_confirmed))
            return make_result("ok", "fake", "Done, sir.")

        for module in (fast_path, tool_registry):
            monkeypatch.setattr(module, "manage_app", _record)
            monkeypatch.setattr(module, "control_media_focus", _record)

    def ask_model_path(self, command: str) -> dict[str, Any]:
        if command == "lock the screen":
            return self.executor.execute(
                "control_media_focus", {"action": "lock_screen", "_python_confirmed": True}
            )
        return self.executor.execute(
            "manage_app",
            {"operation": "close", "app_name": command.split()[1], "_python_confirmed": True},
        )


@pytest.fixture
def jarvis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Jarvis:
    return _Jarvis(tmp_path, monkeypatch)


def test_every_action_offered_to_the_model_has_a_risk_level() -> None:
    names = {
        "control_volume": ("volume", "operation"),
        "control_brightness": ("brightness", "operation"),
        "control_media_focus": ("media_focus", "action"),
        "manage_app": ("apps", "operation"),
        "get_performance_status": ("performance", "metric"),
        "read_database": ("database", "query_type"),
        "write_note": ("notes", "operation"),
    }
    for declaration in build_gemini_tool_declarations().function_declarations:
        if declaration.name == "open_workspace":
            assert get_risk("workspace", "open") == "reversible"
            continue
        tool, param = names[declaration.name]
        for action in declaration.parameters_json_schema["properties"][param]["enum"]:
            assert get_risk(tool, action) is not None, (tool, action)


def test_app_close_risk_levels() -> None:
    asks = {app for app in ALLOWED_APPS if get_risk("apps", "close", app) == "destructive"}
    assert asks == ASKS_BEFORE_CLOSING
    assert get_risk("apps", "close", "some_new_app") == "destructive"


@pytest.mark.parametrize("command", DESTRUCTIVE_COMMANDS)
@pytest.mark.parametrize("source", ["fast_path", "model"])
def test_destructive_action_never_runs_without_yes(
    jarvis: _Jarvis, command: str, source: str
) -> None:
    def ask() -> dict[str, Any]:
        if source == "model":
            return jarvis.ask_model_path(command)
        match = jarvis.router.route(command)
        assert match is not None
        return match.result

    for refusal in ("no", "", "what is the weather outside today"):
        assert ask()["status"] == "needs_confirmation"
        jarvis.router.route(refusal)
        jarvis.router.route("yes")  # A late yes must not revive the cancelled action
        assert jarvis.calls == []

    ask()
    jarvis.router.route("yes")
    assert len(jarvis.calls) == 1 and jarvis.calls[0][-1] is True

    done, held = jarvis.repo.list_recent_tool_calls(limit=2)
    assert (done["risk"], done["confirmed"], done["status"]) == ("destructive", True, "ok")
    assert (held["risk"], held["confirmed"], held["status"]) == (
        "destructive",
        False,
        "needs_confirmation",
    )
    assert (done["tool"], done["action"]) == (held["tool"], held["action"])


@pytest.mark.parametrize("app", sorted(set(ALLOWED_APPS) - ASKS_BEFORE_CLOSING))
def test_reversible_close_runs_at_once_for_the_user_but_not_the_model(jarvis: _Jarvis, app: str) -> None:
    spoken = app.replace("_", " ")
    assert jarvis.router.route(f"close {spoken}") is not None
    assert len(jarvis.calls) == 1
    assert jarvis.gate.get_active() is None

    guessed = jarvis.executor.execute("manage_app", {"operation": "close", "app_name": spoken})
    assert guessed["status"] == "needs_confirmation"
    assert len(jarvis.calls) == 1
    jarvis.router.route("yes")
    assert len(jarvis.calls) == 2


def test_tool_blocks_destructive_close_even_without_the_checkpoint() -> None:
    for app in ASKS_BEFORE_CLOSING:
        assert manage_app("close", app)["status"] == "needs_confirmation"


def test_unlabelled_action_is_refused_and_logged_without_its_name(jarvis: _Jarvis) -> None:
    ran: list[bool] = []
    runner = ToolRunner(repository=jarvis.repo, confirmation_gate=jarvis.gate)
    result = runner.run("files", "delete_all", lambda: ran.append(True) or {})
    assert result["status"] == "error"

    secret = "my secret sentence"
    jarvis.executor.execute(secret, {})
    jarvis.executor.execute("control_media_focus", {"action": secret})
    jarvis.executor.execute("manage_app", {"operation": "close", "app_name": secret})
    assert ran == [] and jarvis.calls == []

    rows = jarvis.repo.list_recent_tool_calls(limit=10)
    assert len(rows) == 4
    assert {(r["tool"], r["action"], r["risk"], r["status"]) for r in rows} == {
        ("unknown", "unknown", "unknown", "error")
    }


def test_new_destructive_tool_is_held_automatically(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(risk.ACTION_RISKS, ("files", "delete"), "destructive")
    ran: list[bool] = []
    runner = ToolRunner(repository=jarvis.repo, confirmation_gate=jarvis.gate)
    result = runner.run("files", "delete", lambda: ran.append(True) or {})
    assert result["status"] == "needs_confirmation"
    assert ran == []


def test_run_confirmed_needs_a_pending_action(jarvis: _Jarvis) -> None:
    ran: list[bool] = []
    runner = ToolRunner(repository=jarvis.repo, confirmation_gate=jarvis.gate)
    assert runner.run_confirmed(lambda: ran.append(True) or {})["status"] == "error"
    assert ran == []


def test_audit_log_has_no_transcript_column_and_failures_are_logged(jarvis: _Jarvis) -> None:
    def _boom() -> dict[str, Any]:
        raise OSError("device missing")

    runner = ToolRunner(repository=jarvis.repo, confirmation_gate=jarvis.gate)
    assert runner.run("volume", "set", _boom)["status"] == "error"
    assert jarvis.repo.list_recent_tool_calls(limit=1)[0]["status"] == "error"

    conn = get_connection(jarvis.repo.db_path)
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tool_audit)")}
    finally:
        conn.close()
    assert columns == {"id", "timestamp", "tool", "action", "risk", "confirmed", "status"}


def test_a_second_destructive_request_replaces_the_first(jarvis: _Jarvis) -> None:
    jarvis.router.route("close chrome")
    second = jarvis.router.route("close edge")
    assert second is not None and second.result["message"] == "Close Edge? Yes or no."
    jarvis.router.route("yes")
    assert jarvis.calls == [("close", "edge", True)]
