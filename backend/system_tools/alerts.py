"""Optional spoken alerts about this PC: low battery and low disk space."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from datetime import datetime
from datetime import time as clock_time

import psutil

from backend.config import QuietHours

logger = logging.getLogger(__name__)

LOW_BATTERY_PERCENT = 15
LOW_DISK_GB = 10
CHECK_EVERY_S = 30.0
SAY_AGAIN_AFTER_S = 3600.0


def is_quiet(now: clock_time, hours: QuietHours | None) -> bool:
    if hours is None:
        return False
    start, end = hours
    if start <= end:
        return start <= now < end
    return now >= start or now < end  # Past midnight


def battery_alert() -> str | None:
    battery = psutil.sensors_battery()
    if battery is None or battery.power_plugged or battery.percent >= LOW_BATTERY_PERCENT:
        return None
    return f"Your battery is at {round(battery.percent)} percent and not charging, sir."


def disk_alert() -> str | None:
    drive = os.getenv("SystemDrive", "C:")
    free_gb = psutil.disk_usage(drive + "\\").free / 1024**3
    if free_gb >= LOW_DISK_GB:
        return None
    return f"Only {free_gb:.0f} gigabytes are free on drive {drive[0]}, sir."


class AlertMonitor:
    """Checked while Jarvis waits for the wake word, so an alert never interrupts anything."""

    def __init__(
        self,
        quiet_hours: QuietHours | None,
        *,
        checks: dict[str, Callable[[], str | None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        time_of_day: Callable[[], clock_time] = lambda: datetime.now().time(),
    ) -> None:
        self.quiet_hours = quiet_hours
        self._checks = checks or {"battery": battery_alert, "disk": disk_alert}
        self._clock = clock
        self._time_of_day = time_of_day
        self._next_check = 0.0
        self._last_said: dict[str, float] = {}
        self._waiting: dict[str, str] = {}

    def poll(self) -> bool:
        """Return True when there is something to say."""
        now = self._clock()
        if self._waiting or now < self._next_check:
            return bool(self._waiting)
        self._next_check = now + CHECK_EVERY_S
        if is_quiet(self._time_of_day(), self.quiet_hours):
            return False
        for name, check in self._checks.items():
            last = self._last_said.get(name)
            if last is not None and now - last < SAY_AGAIN_AFTER_S:
                continue
            try:
                message = check()
            except Exception as exc:
                logger.warning("Could not check the %s: %s", name, exc)
                continue
            if message:
                self._waiting[name] = message
        return bool(self._waiting)

    def discard(self) -> None:
        """Forget what was not said, so it is checked again rather than spoken late."""
        self._waiting.clear()

    def take(self) -> str:
        """Return what to say, starting the hour before it may be said again."""
        now = self._clock()
        self._last_said.update(dict.fromkeys(self._waiting, now))
        text = " ".join(self._waiting.values())
        self._waiting.clear()
        return text
