"""Deterministic parser for spoken timer and reminder commands."""

from __future__ import annotations

import re

from backend.system_tools.timers import TimerCommand, TimerSelector

_UNIT_SECONDS = {"hour": 3600, "hr": 3600, "minute": 60, "min": 60, "second": 1, "sec": 1}
_UNIT = r"(?:hour|hr|minute|min|second|sec)s?"
_NOUN = r"(?:timer|alarm|reminder)"
# "the timer", "my 10 minute timer", "the pasta timer"
_TARGET = rf"(?:(?:the|my|that|this)\s+)?(?:(?P<target>.+?)\s+)?(?P<noun>{_NOUN}s?)"


def parse_duration(text: str) -> int | None:
    """Return seconds for phrases like "1 hour 30 minutes" or "half an hour"."""
    text = re.sub(rf"\b(\d+|an?) ({_UNIT}) and a half\b", r"\1 and a half \2", text)
    text = re.sub(r"\ban? and a half\b", "1.5", text)
    text = re.sub(r"\b(\d+) and a half\b", r"\1.5", text)
    text = re.sub(r"\b(\d+) and a quarter\b", r"\1.25", text)
    text = re.sub(rf"\b(?:a )?half (?:an? )?(?={_UNIT}\b)", "0.5 ", text)
    text = re.sub(rf"\b3 quarters of an? (?={_UNIT}\b)", "0.75 ", text)
    text = re.sub(rf"\b(?:a )?quarter (?:of )?(?:an? )?(?={_UNIT}\b)", "0.25 ", text)
    text = re.sub(rf"\ban? (?={_UNIT}\b)", "1 ", text)

    part = rf"\d+(?:\.\d+)? {_UNIT}"
    if not re.fullmatch(rf"{part}(?: (?:and )?{part})*", text):
        return None
    total = 0.0
    previous = float("inf")
    for number, unit in re.findall(rf"(\d+(?:\.\d+)?) ({_UNIT})", text):
        size = _UNIT_SECONDS[unit.rstrip("s")]
        if size >= previous:  # Units must go down: hours, minutes, seconds
            return None
        previous = size
        total += float(number) * size
    return round(total)


def _selector(match: re.Match[str]) -> TimerSelector:
    target = match.group("target")
    if target is not None and re.fullmatch(r"both(?: of)?(?: the| my)?", target):
        return TimerSelector(everything=True, both=True)
    if target in ("all", "all the", "all my", "all of the", "all of my", "every"):
        return TimerSelector(everything=True)
    if target is None:
        return TimerSelector(everything=match.group("noun").endswith("s"))
    duration = parse_duration(target)
    return TimerSelector(duration_s=duration) if duration else TimerSelector(text=target)


def parse_timer_command(text: str) -> TimerCommand | None:
    """Return the timer command in a normalized transcript, or None if it is something else."""
    if not re.search(rf"\b(?:{_NOUN}s?|remind|snooze|left|{_UNIT})\b", text):
        return None
    if ";" in text or re.search(r"\b(?:then|also)\b", text):
        return None
    return (
        _parse_list(text)
        or _parse_reminder(text)
        or _parse_set(text)
        or _parse_change(text)
        or _parse_cancel(text)
    )


def parse_several_timers(text: str) -> list[TimerCommand]:
    """Parse "a timer for 10 minutes and one for 5 minutes"; return [] if it is not that."""
    if ";" in text or re.search(r"\b(?:then|also)\b", text):
        return []
    text = re.sub(r"^(?:(?:set|start|create) )?\d timers (?:1 )?(?:for|of) ", "set a timer for ", text)
    commands: list[TimerCommand] = []
    # "1 hour and 30 minutes" is one length, so an "and" splits only where both sides work
    parts = re.split(r" and ", text)
    current = parts[0]
    for part in parts[1:]:
        later = re.sub(
            rf"^(?:(?:set|start) )?(?:(?:an?|1|another|the)(?: other| more)? )?(?:timer? )?(?:for )?"
            rf"(?=\d|an? {_UNIT}\b|half )",
            "set a timer for ",
            part,
        )
        if _parse_set(part):  # Already complete: "a 10 minute timer"
            later = part
        done = _parse_set(current)
        joined = _parse_set(f"{current} and {part}")
        if joined is None and done is not None and done.seconds and _parse_set(later):
            commands.append(done)
            current = later
        else:
            current = f"{current} and {part}"
    last = _parse_set(current)
    if not commands or last is None or not last.seconds:
        return []
    return [*commands, last]


def _parse_list(text: str) -> TimerCommand | None:
    if re.fullmatch(
        r"(?:how (?:long|much time|much longer|many minutes) (?:is |are |do i have )?(?:left|remaining)|"
        r"(?:whats |what is )?(?:the )?time (?:left|remaining)|whats left)"
        rf"(?: (?:on|for|in) (?:the |my )?(?:.+ )?{_NOUN}s?)?"
        rf"|(?:check|list|show|show me|what are|read) (?:the |my |all my )?{_NOUN}s?"
        rf"|{_NOUN}s? status|(?:what|which|any) {_NOUN}s? (?:are |do i have )?(?:running|active|set)?",
        text,
    ):
        return TimerCommand("list")
    return None


def _parse_reminder(text: str) -> TimerCommand | None:
    m = re.fullmatch(r"(?:remind me|set (?:a |another )?reminder)(?: (.+))?", text)
    if not m or m.group(1) is None:
        return None
    rest = m.group(1)
    # "in 30 minutes to drink water", "for 30 minutes"
    if m := re.fullmatch(r"(?:in|for) (.+?)(?: (?:to|about|for|that) (.+))?", rest):
        if (seconds := parse_duration(m.group(1))) is not None:
            return TimerCommand("set", seconds, m.group(2), is_reminder=True)
    # "to drink water in 30 minutes"
    if m := re.fullmatch(r"(?:to|about|for|that) (.+) in (.+)", rest):
        if (seconds := parse_duration(m.group(2))) is not None:
            return TimerCommand("set", seconds, m.group(1), is_reminder=True)
    # No usable time ("remind me to call mom", "... at 5 pm"): ask for one locally
    if rest.startswith("to "):
        return TimerCommand("set", label=rest[3:], is_reminder=True)
    return None


def _parse_set(text: str) -> TimerCommand | None:
    start = r"(?:(?:set|start|create|make|begin)(?: me)? )?(?:up )?(?:an? |1 |another |the |my )?"
    if re.fullmatch(r"(?:set|start|create)(?: me)? (?:an? |another )(?:timer|alarm)", text):
        return TimerCommand("set")
    # "set a timer for 10 minutes", "set a pasta timer for 10 minutes"
    if m := re.fullmatch(
        rf"{start}(?:(?P<name>\w+) )?(?:timer|alarm) (?:for|of) (?P<time>.+?)(?: for (?P<label>.+))?",
        text,
    ):
        if (seconds := parse_duration(m.group("time"))) is not None:
            return TimerCommand("set", seconds, m.group("label") or m.group("name"))
    # "10 minute timer", "set a 10 minute timer for pasta"
    if m := re.fullmatch(rf"{start}(?P<time>.+?) (?:timer|alarm)(?: for (?P<label>.+))?", text):
        time_text = m.group("time")
        seconds = parse_duration(time_text) or parse_duration(f"a {time_text}")
        if seconds is not None:
            return TimerCommand("set", seconds, m.group("label"))
    return None


def _parse_change(text: str) -> TimerCommand | None:
    if m := re.fullmatch(rf"snooze(?: (?:it|{_TARGET}))?(?: (?:for )?(?P<time>\d.*|an? .*|half .*))?", text):
        seconds = parse_duration(m.group("time")) if m.group("time") else None
        if m.group("time") and seconds is None:
            return None
        selector = _selector(m) if m.group("noun") else TimerSelector()
        return TimerCommand("snooze", seconds, selector=selector)

    # "add 5 minutes to the timer", "5 more minutes"
    without_more = re.sub(r"\bmore ", "", re.sub(r" more\b(?= (?:to|on)\b|$)", "", text))
    if m := re.fullmatch(rf"add (?P<time>.+?)(?: (?:to|on) {_TARGET})?", without_more):
        return _timed("add", m)
    if without_more != text and (
        seconds := parse_duration(without_more.removeprefix("give me "))
    ) is not None:
        return TimerCommand("add", seconds)
    if m := re.fullmatch(rf"(?:extend|increase) {_TARGET} by (?P<time>.+)", text):
        return _timed("add", m)

    # "take 2 minutes off", "shorten the timer by 2 minutes"
    if m := re.fullmatch(
        rf"(?:take|remove|subtract|cut) (?P<time>.+?) (?:off|from)(?: of)?(?: {_TARGET})?", text
    ):
        return _timed("subtract", m)
    if m := re.fullmatch(rf"(?:shorten|reduce|decrease) {_TARGET} by (?P<time>.+)", text):
        return _timed("subtract", m)

    # "change the timer to 20 minutes"
    if m := re.fullmatch(
        rf"(?:change|update|make|move|set|reset|edit|switch) {_TARGET}(?: to| for)? (?P<time>.+)", text
    ):
        if command := _timed("change", m):
            return command
    if m := re.fullmatch(
        rf"(?:rename|name|call) {_TARGET} (?:to |as )?(?P<label>.+)"
        r"|(?:change|update|edit) (?:the |my )?(?P<reminder>reminder) to (?P<text>\D.*)",
        text,
    ):
        label = m.group("label") or m.group("text")
        selector = TimerSelector() if m.group("reminder") else _selector(m)
        return TimerCommand("rename", label=label, selector=selector)
    return None


def _timed(action: str, match: re.Match[str]) -> TimerCommand | None:
    seconds = parse_duration(match.group("time"))
    if seconds is None:
        return None
    selector = _selector(match) if match.group("noun") else TimerSelector()
    return TimerCommand(action, seconds, selector=selector)  # type: ignore[arg-type]


def _parse_cancel(text: str) -> TimerCommand | None:
    m = re.fullmatch(
        rf"(?:cancel|stop|delete|remove|clear|end|dismiss|turn off) {_TARGET}"
        r"(?: (?:to|for|about) (?P<label>.+))?",
        text,
    )
    if not m:
        return None
    selector = TimerSelector(text=m.group("label")) if m.group("label") else _selector(m)
    return TimerCommand("cancel", selector=selector)
