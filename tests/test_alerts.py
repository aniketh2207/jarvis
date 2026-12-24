"""Tests for spoken alerts: limits, the hour between repeats, quiet hours and never interrupting."""

from __future__ import annotations

from datetime import time as clock_time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.config import load_settings, parse_quiet_hours
from backend.db.repository import JarvisRepository
from backend.system_tools import alerts
from backend.system_tools.alerts import AlertMonitor, is_quiet
from tests.test_timers import SPOKEN, _add_due, _Loop

BATTERY = "Your battery is at 12 percent and not charging, sir."


@pytest.fixture
def repo(tmp_path: Path) -> JarvisRepository:
    return JarvisRepository(tmp_path / "jarvis.db")


class _Pc:
    """A monitor whose clock and readings the test controls."""

    def __init__(self, quiet_hours: str = "") -> None:
        self.seconds = 1000.0
        self.time_of_day = clock_time(12, 0)
        self.problems: dict[str, str | None] = {"battery": None, "disk": None}
        self.monitor = AlertMonitor(
            parse_quiet_hours(quiet_hours),
            checks={name: lambda name=name: self.problems[name] for name in self.problems},  # type: ignore[misc]
            clock=lambda: self.seconds,
            time_of_day=lambda: self.time_of_day,
        )

    def after(self, seconds: float) -> str | None:
        """Let time pass, then return what Jarvis would say."""
        self.seconds += seconds
        return self.monitor.take() if self.monitor.poll() else None


@pytest.mark.parametrize(
    ("percent", "plugged", "expected"),
    [(12, False, BATTERY), (15, False, None), (12, True, None)],
)
def test_battery_limit(
    monkeypatch: pytest.MonkeyPatch, percent: int, plugged: bool, expected: str | None
) -> None:
    battery = SimpleNamespace(percent=percent, power_plugged=plugged)
    monkeypatch.setattr(alerts.psutil, "sensors_battery", lambda: battery)
    assert alerts.battery_alert() == expected


def test_a_pc_without_a_battery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(alerts.psutil, "sensors_battery", lambda: None)
    assert alerts.battery_alert() is None


@pytest.mark.parametrize(
    ("free_gb", "expected"), [(8, "Only 8 gigabytes are free on drive C, sir."), (10, None)]
)
def test_disk_limit(monkeypatch: pytest.MonkeyPatch, free_gb: int, expected: str | None) -> None:
    monkeypatch.setenv("SystemDrive", "C:")
    monkeypatch.setattr(
        alerts.psutil, "disk_usage", lambda _path: SimpleNamespace(free=free_gb * 1024**3)
    )
    assert alerts.disk_alert() == expected


def test_each_alert_waits_an_hour_on_its_own() -> None:
    pc = _Pc()
    assert pc.after(0) is None
    pc.problems["battery"] = "Battery."
    assert pc.after(30) == "Battery."
    assert pc.after(1800) is None
    pc.problems["disk"] = "Disk."
    assert pc.after(30) == "Disk."  # A different alert does not wait for the first one
    assert pc.after(1770) == "Battery."
    assert pc.after(60) is None
    assert pc.after(1800) == "Disk."


def test_an_unspoken_alert_is_checked_again_rather_than_said_late() -> None:
    pc = _Pc()
    pc.problems["battery"] = "Battery."
    assert pc.monitor.poll()
    pc.monitor.discard()  # The user said "Hey Jarvis" at that moment, then plugged it in
    pc.problems["battery"] = None
    assert pc.after(30) is None
    pc.problems["battery"] = "Battery."
    assert pc.after(30) == "Battery."  # The hour did not start, because nothing was said


def test_quiet_hours_hold_alerts_back() -> None:
    pc = _Pc("22:00-07:00")
    pc.problems["battery"] = "Battery."
    pc.time_of_day = clock_time(23, 30)
    assert pc.after(30) is None
    pc.time_of_day = clock_time(7, 0)
    assert pc.after(30) == "Battery."


@pytest.mark.parametrize(
    ("hours", "now", "quiet"),
    [
        ("22:00-07:00", clock_time(22, 0), True),
        ("22:00-07:00", clock_time(3, 0), True),
        ("22:00-07:00", clock_time(7, 0), False),
        ("13:00 - 14:30", clock_time(14, 0), True),
        ("13:00-14:30", clock_time(14, 30), False),
        ("", clock_time(3, 0), False),
    ],
)
def test_is_quiet(hours: str, now: clock_time, quiet: bool) -> None:
    assert is_quiet(now, parse_quiet_hours(hours)) is quiet


@pytest.mark.parametrize("raw", ["ten to seven", "22:00", "22:00-07:00-08:00", "25:00-07:00"])
def test_bad_quiet_hours_are_explained(raw: str) -> None:
    with pytest.raises(ValueError, match="QUIET_HOURS must look like"):
        parse_quiet_hours(raw)


def test_a_failing_check_does_not_stop_the_others() -> None:
    def _broken() -> str:
        raise OSError("no sensor")

    monitor = AlertMonitor(None, checks={"battery": _broken, "disk": lambda: "Disk."})
    assert monitor.poll() and monitor.take() == "Disk."


def _switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPOKEN_ALERTS", "true")
    monkeypatch.setenv("QUIET_HOURS", "")
    monkeypatch.setattr(alerts, "battery_alert", lambda: BATTERY)
    monkeypatch.setattr(alerts, "disk_alert", lambda: None)


def _run(repo: Any, tmp_path: Path, monkeypatch: Any, wakes: list[str], replies: list[str]) -> _Loop:
    return _Loop(repo, tmp_path, monkeypatch, wakes=wakes, replies=replies)


def test_an_alert_waits_for_standby_and_does_not_listen_afterwards(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_on(monkeypatch)
    loop = _run(repo, tmp_path, monkeypatch, ["wake", "timer"], ["how long is left"])
    assert loop.exit_code == 0
    assert loop.events[0] == "listen" and loop.events[2] == "listen"  # Command, then follow-up
    assert loop.events[3:] == ["chime", BATTERY]
    row = repo.list_recent_interactions(limit=1)[0]
    assert (row["raw_transcript"], row["tool_name"]) == ("[alert]", "alerts")


def test_a_timer_goes_before_an_alert_and_still_repeats(
    repo: JarvisRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_on(monkeypatch)
    _add_due(repo)
    loop = _run(repo, tmp_path, monkeypatch, ["timer", "timer"], [])
    assert loop.events == ["chime", SPOKEN, "listen", "chime", BATTERY]
    assert repo.list_timers()[0]["next_announce_at"] is not None  # The alert did not answer it


def test_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SPOKEN_ALERTS", "QUIET_HOURS"):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings(env_path=tmp_path / "none.env")
    assert settings.spoken_alerts is False
    assert settings.quiet_hours == (clock_time(22, 0), clock_time(7, 0))
