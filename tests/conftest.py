"""Shared test guards."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from backend.router import fast_path
from backend.system_tools import apps, media_focus, watch, workspace


@pytest.fixture(autouse=True, scope="session")
def block_starting_programs() -> Iterator[None]:
    """Stop every launcher where it reaches Windows, also in fixtures shared by several tests."""

    def _blocked() -> Any:
        raise AssertionError("Test tried to start a real program")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(workspace, "_load_win32_launch_apis", _blocked)
        yield


@pytest.fixture(autouse=True)
def block_real_desktop_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop any test from acting on real apps, pressing media keys taking a real picture or using
    the real clipboard."""

    def _blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Test tried to act on the real desktop")

    monkeypatch.setattr(apps, "_send_wm_close_to_pids", _blocked)
    monkeypatch.setattr(apps, "launch_win32_no_focus", _blocked)
    monkeypatch.setattr(workspace, "launch_win32_no_focus", _blocked)
    for name in ("capture_png", "read_clipboard", "write_clipboard", "active_window"):
        monkeypatch.setattr(fast_path, name, _blocked)
    for name in ("check_window", "window_pixels"):
        monkeypatch.setattr(watch, name, _blocked)
    monkeypatch.setattr(media_focus, "_send_virtual_key", _blocked)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Show the accuracy recorded by test_eval_commands.py after every run."""
    lines = [
        value
        for outcome in ("passed", "failed")
        for report in terminalreporter.stats.get(outcome, [])
        for name, value in getattr(report, "user_properties", [])
        if name == "accuracy"
    ]
    if lines:
        terminalreporter.section("command accuracy")
        terminalreporter.write_line(", ".join(lines))
