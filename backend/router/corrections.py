"""Repairs for commands that speech recognition commonly gets slightly wrong.

Used only when a normalized transcript matches no command as heard. A repaired command goes
through the same risk checkpoint, so a destructive one still asks first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher

from backend.system_tools.apps import APP_ALIASES
from backend.system_tools.risk import get_risk

_LENGTH = r"(?:\d|an? |half ).*(?:hour|hr|minute|min|second|sec)s?"
_APP_MATCH = 0.8
_NOTEPAD = re.compile(r"note?s? ?(?:pad|back|bad|bat)|noted|not ed")


def similarity(first: str, second: str) -> float:
    return SequenceMatcher(None, first, second).ratio()


def closest(heard: str, options: Iterable[str], cutoff: float) -> str | None:
    """Return the best option, or None if nothing is close or two are equally close."""
    scored = sorted(((similarity(heard, option), option) for option in options), reverse=True)
    if not scored or scored[0][0] < cutoff:
        return None
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def correct_misheard(text: str) -> str | None:
    """Return the command a normalized transcript most likely meant, or None."""
    if text.endswith(" jarvis"):  # "stop the timer jarvis"
        without_name = text.removesuffix(" jarvis")
        return correct_misheard(without_name) or without_name
    if m := re.fullmatch(r"(?:both|all) ((?:stop|cancel) (?:both|all) .*)", text):
        return m.group(1)
    # "cast all the timer" for "cancel all the timers"
    if m := re.fullmatch(
        r"(?:cast|council|castle|counsel|cancer|cancelled) (?P<which>all |both )?(?:the |my )?timers?",
        text,
    ):
        return f"cancel {m.group('which') or ''}the timers" if m.group("which") else "cancel the timer"
    # "snows for 1 minute", "smooth for 1 minute", "snoozed the timer"
    if m := re.fullmatch(
        rf"(?:snows?|smooth|choose|use|snoo\w*|snus\w*)(?: (?:it|(?:the|a|my) timer))?(?: for)? ({_LENGTH})",
        text,
    ):
        return f"snooze the timer for {m.group(1)}"
    if re.fullmatch(r"(?:snows?|snoo\w*|snus\w*) (?:it|(?:the|a|my) timer)", text):
        return "snooze the timer"
    # "i have 1 minute to the timer", or "1 minute to the timer" when "add" was lost
    if m := re.fullmatch(
        rf"(?:(?:i have|i had|i add|have|had|and|at|ad|in) )?({_LENGTH}) (?:to|on) (?:the |my )?timer",
        text,
    ):
        return f"add {m.group(1)} to the timer"
    # "time for 10 minutes", "so timer for 10 minutes"
    if m := re.fullmatch(
        rf"(?:(?:set|so|said|sat|sit|sent) )?(?:(?:an?|the|1) )?timer? (?:for|of) ({_LENGTH})", text
    ):
        return f"set a timer for {m.group(1)}"
    if re.fullmatch(r"(?:not|look|log|luck|locked|block) the (?:screen|pc|computer)", text):
        return "lock the screen"
    if m := re.fullmatch(r"(open|launch|start|close|quit|exit) (?:the )?(.+)", text):
        return _correct_app(m.group(1), m.group(2))
    return None


def _correct_app(verb: str, heard: str) -> str | None:
    if heard in APP_ALIASES:
        return None
    names = {alias.replace(" ", ""): alias for alias in APP_ALIASES if len(alias) >= 4}
    if _NOTEPAD.fullmatch(heard):
        name = "notepad"
    elif match := closest(heard.replace(" ", ""), names, _APP_MATCH):
        name = names[match]
    else:
        return None
    # A guess may close an app only if Jarvis asks first
    if verb in ("close", "quit", "exit"):
        if get_risk("apps", "close", APP_ALIASES[name]) != "destructive":
            return None
    return f"{verb} {name}"
