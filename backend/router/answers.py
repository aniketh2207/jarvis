"""Reads a short reply as the answer to the question Jarvis just asked."""

from __future__ import annotations

import re
from dataclasses import replace

from backend.router.corrections import similarity
from backend.router.timer_commands import parse_duration
from backend.system_tools.notes import NoteCommand, find_matching
from backend.system_tools.questions import Choice, Question
from backend.system_tools.timers import TimerCommand, TimerSelector

NEVER_MIND = frozenset({
    "never mind", "nevermind", "forget it", "no", "nope", "none", "none of them", "neither",
    "nothing", "cancel", "stop", "leave it",
})

# As an answer to "which one?", these are almost certainly "both"
_BOTH = r"(?:both|vote|votes|boat|boats|bolt|bought|booth|bote|bose)"
_LEAD_IN = re.compile(
    r"^(?:(?:um|uh|no|yes|i mean|i meant|its|it is|just|stop|cancel|delete|remove|end|dismiss|"
    r"snooze|change|mark|do)\s+)+"
)
_ORDINALS = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3,
    "last": -1,
}
_CLOSE_ENOUGH = 0.75


def answer_question(
    question: Question, normalized: str
) -> TimerCommand | NoteCommand | None:
    """Return the completed command, or None if the reply is not a clear answer.

    A note's own words are not handled here because any reply could be one.
    """
    command = question.command
    if question.kind == "timer_length":
        text = re.sub(r"^(?:(?:in|for|about|make it|set it for|set it to)\s+)+", "", normalized)
        seconds = parse_duration(f"{text} minutes" if re.fullmatch(r"\d+(?:\.\d+)?", text) else text)
        return replace(command, seconds=seconds) if seconds else None
    if question.kind not in ("which_timer", "which_todo"):
        return None

    chosen = _choose(question, normalized)
    if not chosen:
        return None
    ids = tuple(choice.id for choice in chosen)
    if question.kind == "which_timer":
        return replace(command, selector=TimerSelector(ids=ids))
    return replace(command, ids=ids)


def _choose(question: Question, reply: str) -> list[Choice]:
    choices = list(question.choices)
    text = _LEAD_IN.sub("", reply)
    things = r"(?:timer|alarm|reminder|to do|todo|note)s?"
    them = rf"(?: of)?(?: (?:them|the|my|those|these))*(?: {things})?"
    # "both", "both of them", "both stop both the timers"
    if re.fullmatch(rf"all{them}|everything|all (?:2|3|4)", text):
        return choices
    if len(choices) == 2 and re.fullmatch(rf"{_BOTH}{them}(?: (?:stop|cancel) {_BOTH}{them})?", text):
        return choices

    text = re.sub(r"^(?:the|my|a) ", "", text)
    text = re.sub(rf" (?:1|{things})$", "", text)  # "the 5 minute one" is "5 minute 1" by now
    if text in _ORDINALS:
        index = _ORDINALS[text]
        return choices[index:][:1] if index < len(choices) else []
    if m := re.fullmatch(r"(number |item |option )?(\d+)", text):
        number = int(m.group(2))
        same_length = [c for c in choices if c.duration_s == number * 60]
        if m.group(1) is None and len(same_length) == 1:  # "the 5" when one is 5 minutes
            return same_length
        return [c for c in choices if c.number == number]
    if seconds := parse_duration(text):
        matches = [c for c in choices if c.duration_s == seconds]
        return matches if len(matches) == 1 else []

    if question.kind == "which_todo":
        matches = find_matching([(c, c.text) for c in choices], text)
        return matches if len(matches) == 1 else []
    matches = [c for c in choices if c.text and similarity(text, c.text) >= _CLOSE_ENOUGH]
    return matches if len(matches) == 1 else []
