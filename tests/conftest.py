"""Shared test guards."""

from __future__ import annotations

from typing import Any

import pytest

from backend.system_tools import apps, media_focus, workspace


@pytest.fixture(autouse=True)
def block_real_desktop_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop any test from opening or closing real apps, or pressing media keys."""

    def _blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Test tried to act on the real desktop")

    monkeypatch.setattr(apps, "_send_wm_close_to_pids", _blocked)
    monkeypatch.setattr(apps, "launch_win32_no_focus", _blocked)
    monkeypatch.setattr(workspace, "launch_win32_no_focus", _blocked)
    monkeypatch.setattr(media_focus, "_send_virtual_key", _blocked)
