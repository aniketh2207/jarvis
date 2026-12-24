"""Local timers and reminders: set, change, snooze, cancel and announce (₹0, no model call)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.db.repository import JarvisRepository
from backend.system_tools.contracts import make_result
from backend.system_tools.questions import Choice, Question, ask

MAX_TIMER_SECONDS = 24 * 3600
REPEAT_AFTER_SECONDS = 60
DEFAULT_SNOOZE_SECONDS = 5 * 60
LATE_NOTICE_SECONDS = 120

TimerAction = Literal["set", "add", "subtract", "change", "snooze", "rename", "cancel", "list"]


@dataclass(frozen=True)
class TimerSelector:
    """Which timer a command is about; an empty selector means "the timer"."""

    duration_s: int | None = None
    text: str | None = None
    everything: bool = False
    both: bool = False  # "both timers" only makes sense when there are two
    ids: tuple[int, ...] = ()  # Chosen by answering "Which one, sir?"


@dataclass(frozen=True)
class TimerCommand:
    action: TimerAction
    seconds: int | None = None
    label: str | None = None
    is_reminder: bool = False
    selector: TimerSelector = field(default_factory=TimerSelector)


def format_duration(seconds: float, *, adjective: bool = False) -> str:
    """Return "1 hour 30 minutes", or "1 hour 30 minute" when used as an adjective."""
    total = max(0, round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        secs = 0  # Seconds are noise once hours are involved
    parts = [
        f"{value} {unit}" + ("" if value == 1 or adjective else "s")
        for value, unit in ((hours, "hour"), (minutes, "minute"), (secs, "second"))
        if value
    ]
    return " ".join(parts) or "0 seconds"


def describe_timer(row: dict[str, Any]) -> str:
    """Return a spoken name such as "pasta timer" or "10 minute timer"."""
    noun = "reminder" if row["is_reminder"] else "timer"
    return f"{row['label'] or format_duration(row['duration_s'], adjective=True)} {noun}"


def timer_state(row: dict[str, Any]) -> str:
    """Return running, ringing (will repeat once) or missed (HUD only)."""
    return ("running", "ringing", "missed")[min(int(row["announcements"]), 2)]


def timer_snapshot(repository: JarvisRepository) -> list[dict[str, Any]]:
    """Return the timers in the shape the HUD shows."""
    return [
        {
            "id": row["id"],
            "name": describe_timer(row),
            "duration_s": row["duration_s"],
            "due_at": row["due_at"],
            "state": timer_state(row),
        }
        for row in repository.list_timers()
    ]


def run_timer_command(
    repository: JarvisRepository, command: TimerCommand, *, now: float | None = None
) -> dict[str, Any]:
    """Carry out a parsed timer command and return the strict JSON envelope."""
    current = time.time() if now is None else now
    if command.action == "set":
        return _set(repository, command, current)
    rows = repository.list_timers()
    if command.action == "list":
        return _list(rows, current)
    if not rows and command.action == "change":  # "Set the timer to 20 minutes"
        return _set(repository, command, current)
    if not rows:
        return make_result("error", f"timer_{command.action}", "No timers are running, sir.")

    selector = command.selector
    matches = _select(rows, selector)
    finished = [row for row in rows if timer_state(row) != "running"]
    if command.action == "snooze" and selector == TimerSelector():
        # Snoozing is about the timer that finished last, even if another is running
        matches = finished[-1:] or matches
    if command.action == "snooze" and selector.everything:
        matches = finished or matches
    chosen_together = selector.ids or (
        selector.everything and not (selector.both and len(rows) > 2)
    )
    if len(matches) > 1 and chosen_together and command.action != "rename":
        return _run_on_several(repository, matches, command, current)
    if not matches:
        return make_result(
            "error", "timer_select", f"I couldn't find that one, sir. You have {_names(rows)}."
        )
    if len(matches) > 1:
        choices = tuple(
            Choice(row["id"], row["label"] or "", number, row["duration_s"])
            for number, row in enumerate(matches, 1)
        )
        return ask(
            "timer_select",
            f"Which one, sir? You have {_names(matches)}.",
            Question("which_timer", command, choices),
        )

    row = matches[0]
    if command.action == "cancel":
        repository.delete_timers([row["id"]])
        return make_result("ok", "timer_cancel", f"Cancelled the {describe_timer(row)}, sir.")
    if command.action == "rename":
        repository.update_timer(row["id"], label=command.label)
        renamed = describe_timer({**row, "label": command.label})
        return make_result("ok", "timer_rename", f"Renamed it to {renamed}, sir.")
    return _retime(repository, row, command, current)


def _run_on_several(
    repository: JarvisRepository, rows: list[dict[str, Any]], command: TimerCommand, now: float
) -> dict[str, Any]:
    ids = [row["id"] for row in rows]
    if command.action == "cancel":
        repository.delete_timers(ids)
        names = _names(rows, article="the")
        everything = not repository.list_timers()
        message = "All timers cancelled, sir." if everything else f"Cancelled {names}, sir."
        return make_result("ok", "timer_cancel", message)
    for row in rows:
        result = _retime(repository, row, command, now)
        if result["status"] != "ok":
            message = f"I couldn't change the {describe_timer(row)}. {result['message']}"
            return make_result("error", result["action"], message)
    return _list([row for row in repository.list_timers() if row["id"] in ids], now)


def set_several(
    repository: JarvisRepository, commands: list[TimerCommand], *, now: float | None = None
) -> dict[str, Any]:
    """Set every timer in one sentence, or none of them if one has a bad length."""
    if any(not 1 <= (c.seconds or 0) <= MAX_TIMER_SECONDS for c in commands):
        return make_result("error", "timer_set", "Timers can run for up to 24 hours, sir.")
    current = time.time() if now is None else now
    messages = [str(_set(repository, command, current)["message"]) for command in commands]
    return make_result("ok", "timer_set", " ".join(messages), {"count": len(commands)})


def _set(repository: JarvisRepository, command: TimerCommand, now: float) -> dict[str, Any]:
    seconds = command.seconds
    if seconds is None and command.is_reminder:
        return ask(
            "timer_set", "In how long, sir?", Question("timer_length", command)
        )
    if seconds is None:
        return ask("timer_set", "For how long, sir?", Question("timer_length", command))
    if not 1 <= seconds <= MAX_TIMER_SECONDS:
        return make_result("error", "timer_set", "Timers can run for up to 24 hours, sir.")
    repository.add_timer(
        label=command.label,
        is_reminder=command.is_reminder,
        duration_s=seconds,
        due_at=now + seconds,
    )
    length = format_duration(seconds)
    if command.is_reminder:
        what = f": {command.label}" if command.label else ""
        message = f"I'll remind you in {length}, sir{what}."
    else:
        name = f"{command.label} timer" if command.label else "Timer"
        message = f"{name[0].upper()}{name[1:]} set for {length}, sir."
    return make_result("ok", "timer_set", message, {"seconds": seconds})


def _retime(
    repository: JarvisRepository, row: dict[str, Any], command: TimerCommand, now: float
) -> dict[str, Any]:
    action = f"timer_{command.action}"
    seconds = command.seconds or DEFAULT_SNOOZE_SECONDS
    remaining = max(0.0, row["due_at"] - now)
    duration_s = row["duration_s"]
    if command.action == "add":
        remaining += seconds
        duration_s += seconds
    elif command.action == "subtract":
        if seconds >= remaining:
            return make_result(
                "error", action, f"It only has {format_duration(remaining)} left, sir."
            )
        remaining -= seconds
        duration_s = max(1, duration_s - seconds)
    else:  # change or snooze: count down from now
        remaining = seconds
        if command.action == "change":
            duration_s = seconds
    if remaining > MAX_TIMER_SECONDS:
        return make_result("error", action, "Timers can run for up to 24 hours, sir.")

    repository.update_timer(row["id"], duration_s=duration_s, due_at=now + remaining)
    if command.action == "snooze":
        message = f"Snoozed for {format_duration(remaining)}, sir."
    else:
        message = f"Done, sir. {format_duration(remaining)} left."
    return make_result("ok", action, message, {"remaining_s": round(remaining)})


def _list(rows: list[dict[str, Any]], now: float) -> dict[str, Any]:
    if not rows:
        return make_result("ok", "timer_list", "No timers are running, sir.")
    parts = [
        f"{format_duration(row['due_at'] - now)} left on the {describe_timer(row)}"
        if timer_state(row) == "running" and row["due_at"] > now
        else f"the {describe_timer(row)} has finished"
        for row in rows
    ]
    text = ", ".join(parts)
    return make_result("ok", "timer_list", f"{text[0].upper()}{text[1:]}, sir.", {"count": len(rows)})


def _select(rows: list[dict[str, Any]], selector: TimerSelector) -> list[dict[str, Any]]:
    if selector.ids:
        return [row for row in rows if row["id"] in selector.ids]
    if selector.everything:
        return rows
    if selector.duration_s is not None:
        return [row for row in rows if row["duration_s"] == selector.duration_s]
    if selector.text is not None:
        return [row for row in rows if selector.text in (row["label"] or "")]
    # "The timer" is the one that just rang, otherwise a running one, otherwise a missed one.
    for state in ("ringing", "running", "missed"):
        if matches := [row for row in rows if timer_state(row) == state]:
            return matches
    return []


def _names(rows: list[dict[str, Any]], *, article: str = "a") -> str:
    names = [f"{article} {describe_timer(row)}" for row in rows]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def take_due_announcement(repository: JarvisRepository, *, now: float | None = None) -> str | None:
    """Return the words for every timer due now, or None.

    Each timer is marked before it is spoken, so a failure cannot make it ring forever.
    """
    current = time.time() if now is None else now
    sentences: list[str] = []
    for row in repository.list_due_timers(current):
        first = row["announcements"] == 0
        repository.mark_timer_announced(
            row["id"], next_announce_at=current + REPEAT_AFTER_SECONDS if first else None
        )
        if row["is_reminder"] and row["label"]:
            sentence = f"Reminder, sir: {row['label']}."
        else:
            sentence = f"Your {describe_timer(row)} is done, sir."
        late = current - row["due_at"]
        if first and late >= LATE_NOTICE_SECONDS:
            sentence += f" It was due {format_duration(late)} ago."
        sentences.append(sentence)
    return " ".join(sentences) or None


class DueTimerPoller:
    """Cheap due-timer check for the microphone loop, which calls it many times a second."""

    def __init__(self, repository: JarvisRepository, interval_s: float = 1.0) -> None:
        self.repository = repository
        self.interval_s = interval_s
        self.triggered = False
        self._next_check = 0.0

    def reset(self) -> None:
        self.triggered = False

    def poll(self) -> bool:
        """Return True, and stay `triggered`, once a timer is due."""
        if not self.triggered and time.monotonic() >= self._next_check:
            self._next_check = time.monotonic() + self.interval_s
            self.triggered = bool(self.repository.list_due_timers(time.time()))
        return self.triggered
