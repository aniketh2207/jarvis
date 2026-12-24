"""Routines: named lists of existing tool actions, read from data/routines.json."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.system_tools.apps import ALLOWED_APPS, resolve_app_spec
from backend.system_tools.risk import ACTION_RISKS

MAX_STEPS = 20

_ROUTINE_TOOLS = ("volume", "brightness", "media_focus", "workspace", "apps")
_LEVEL_TOOLS = ("volume", "brightness")
_TARGET_TOOLS = ("workspace", "apps")
# Steps that only read something would do nothing useful in a routine.
_ALLOWED_ACTIONS = {
    tool: sorted(a for (t, a), risk in ACTION_RISKS.items() if t == tool and risk != "read")
    for tool in _ROUTINE_TOOLS
}

_PAST_TENSE = {
    "set": "set",
    "increase": "increased",
    "decrease": "decreased",
    "mute": "muted",
    "unmute": "unmuted",
    "open": "opened",
    "close": "closed",
    "start": "started",
    "pause": "paused",
    "toggle": "toggled",
    "skip": "skipped",
    "stop": "stopped",
    "lock": "locked",
    "replay": "replayed",
}
_MEDIA_PHRASES = {
    "play": "start the media",
    "pause": "pause the media",
    "play_pause": "toggle the media",
    "next_track": "skip the track",
    "prev_track": "replay the previous track",
    "stop_media": "stop the media",
    "focus_assist": "toggle focus assist",
    "lock_screen": "lock the screen",
}


@dataclass(frozen=True)
class RoutineStep:
    tool: str
    action: str
    target: str | None = None
    level: int | None = None

    def describe(self, *, ok: bool) -> str:
        """Return e.g. "set the volume to 30", or "couldn't open Chrome" when it failed."""
        if self.tool == "media_focus":
            phrase = _MEDIA_PHRASES[self.action]
        elif self.tool == "workspace":
            phrase = f"open the {self.target} workspace"
        elif self.tool == "apps":
            phrase = f"{self.action} {ALLOWED_APPS[str(self.target)].display_name}"
        else:
            joiner = " to" if self.action == "set" else " by"
            amount = f"{joiner} {self.level}" if self.level is not None else ""
            phrase = f"{self.action} the {self.tool}{amount}"
        if not ok:
            return f"couldn't {phrase}"
        verb, _, rest = phrase.partition(" ")
        return f"{_PAST_TENSE[verb]} {rest}"


@dataclass(frozen=True)
class Routine:
    name: str
    steps: tuple[RoutineStep, ...]


@dataclass(frozen=True)
class RoutineBook:
    """Valid routines by short name ("study"), plus a message for each one left out."""

    routines: dict[str, Routine] = field(default_factory=dict)
    errors: tuple[str, ...] = ()


def short_name(name: str) -> str:
    """Normalize a name and drop the ending, so "Study mode" and "study routine" match."""
    from backend.router.normalizer import normalize_transcript  # The router imports this module

    words = normalize_transcript(name).split()
    while len(words) > 1 and words[-1] in ("mode", "routine"):
        words.pop()
    return " ".join(words)


def join_phrases(phrases: list[str]) -> str:
    if len(phrases) < 3:
        return " and ".join(phrases)
    return f"{', '.join(phrases[:-1])}, and {phrases[-1]}"


def load_routines(path: Path, workspaces: Iterable[str]) -> RoutineBook:
    """Read the routines file, keeping valid routines and explaining the rest."""
    if not path.exists():
        return RoutineBook()
    try:
        content = json.loads(
            path.read_text(encoding="utf-8-sig"), object_pairs_hook=_reject_duplicates
        )
    except (OSError, ValueError) as exc:
        return RoutineBook(errors=(f"{path.name} could not be read: {exc}",))
    entries = content.get("routines") if isinstance(content, dict) else None
    if not isinstance(entries, dict):
        return RoutineBook(errors=(f'{path.name} needs a top-level "routines" object.',))

    known = {alias.strip().lower() for alias in workspaces}
    routines: dict[str, Routine] = {}
    errors: list[str] = []
    for name, steps in entries.items():
        try:
            key = short_name(name)
            if not key:
                raise ValueError("the name is empty")
            if key in routines:
                raise ValueError(f'the name is too close to "{routines[key].name}"')
            if resolve_app_spec(name) is not None:
                raise ValueError("the name is also an app name")
            routines[key] = Routine(name.strip(), _parse_steps(steps, known))
        except ValueError as exc:
            errors.append(f'Routine "{name}": {exc}.')
    return RoutineBook(routines, tuple(errors))


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        names = [key for key, _ in pairs]
        raise ValueError(f'"{next(n for n in names if names.count(n) > 1)}" appears twice')
    return result


def _parse_steps(steps: Any, workspaces: set[str]) -> tuple[RoutineStep, ...]:
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"it needs a list of 1 to {MAX_STEPS} steps")
    parsed = []
    for number, step in enumerate(steps, 1):
        try:
            parsed.append(_parse_step(step, workspaces))
        except ValueError as exc:
            raise ValueError(f"step {number}: {exc}") from exc
    return tuple(parsed)


def _parse_step(step: Any, workspaces: set[str]) -> RoutineStep:
    if not isinstance(step, dict):
        raise ValueError('it must look like {"tool": ..., "action": ...}')
    tool, action = step.get("tool"), step.get("action")
    if tool not in _ROUTINE_TOOLS:
        raise ValueError(f'unknown tool "{tool}"; use one of {", ".join(_ROUTINE_TOOLS)}')
    if action not in _ALLOWED_ACTIONS[tool]:
        raise ValueError(
            f'unknown {tool} action "{action}"; use one of {", ".join(_ALLOWED_ACTIONS[tool])}'
        )

    takes_level = tool in _LEVEL_TOOLS and action in ("set", "increase", "decrease")
    allowed = {"tool", "action"}
    allowed |= {"level"} if takes_level else set()
    allowed |= {"target"} if tool in _TARGET_TOOLS else set()
    if extra := sorted(set(step) - allowed):
        raise ValueError(f'"{extra[0]}" does not belong in a {tool} {action} step')

    level = step.get("level")
    if takes_level and (type(level) is not int or not 0 <= level <= 100):
        raise ValueError('it needs a "level" from 0 to 100')

    target = step.get("target")
    if tool in _TARGET_TOOLS:
        target = target.strip().lower() if isinstance(target, str) else ""
        if tool == "workspace" and target not in workspaces:
            names = ", ".join(sorted(workspaces)) or "none"
            raise ValueError(f'unknown workspace "{target}"; registered: {names}')
        if tool == "apps":
            spec = resolve_app_spec(target)
            if spec is None:
                raise ValueError(f'unknown app "{target}"; use one of {", ".join(sorted(ALLOWED_APPS))}')
            target = spec.canonical
    return RoutineStep(tool, action, target, level)
