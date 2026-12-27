"""Recognises "watch my screen and tell me when the download finishes" and "stop watch mode"."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from backend.router.normalizer import normalize_transcript

WatchAction = Literal["start", "stop", "status"]


@dataclass(frozen=True)
class WatchCommand:
    action: WatchAction
    what: str = ""  # "the download finishes"; empty when the user did not say
    request: str = ""  # The user's whole sentence, for the model


_SCREEN = r"(?:my|the|this|that) (?:screen|display|monitor|window|page|tab)"
_WATCH = (
    r"(?:(?:start|keep|begin|continuously|constantly) )*(?:watch|watching|monitor|monitoring)(?: over)?"
    r"|(?:keep|have) (?:an|your) eye on"
)
_MODE = r"(?:the |my )?(?:screen )?watch ?mode"
_TELL_ME = r"(?:tell|let|notify|alert|warn|inform) me"
_JOIN = r"(?:and then|and|then) "
_REST = (
    r"(?: (?:and|then|to|for|until|till|when|if|once|in case|as soon as|now|while|"
    r"tell|let|notify|alert|warn|inform)\b.*)?"
)
# These are about the PC or the world, not about what a window shows
_NOT_ON_SCREEN = (
    r"(?!(?:\w+ )*?(?:battery|cpu|processor|ram|memory|disk|storage|temperature|volume|time|clock|"
    r"timers?|alarms?|reminders?|weather|news|prices?|scores?|stocks?)\b)"
)
_START = re.compile(
    r"(?:(?:i want|i need|id like) you to )?(?:"
    rf"(?:{_WATCH}) {_SCREEN}{_REST}|"
    rf"(?:(?:start|run|begin|enter|enable|activate|use|turn on|switch on) )?{_MODE}(?: on)?{_REST}|"
    # "Start watching and tell me when it is done"
    rf"(?:start|keep) watching (?:{_JOIN})?{_TELL_ME}\b.* (?:when|if|once|as soon as) .+|"
    # "Watch this download and tell me when it is done"
    rf"(?:{_WATCH}) (?:this|that|my|the) {_NOT_ON_SCREEN}\w+(?: (?!and |then )\w+){{0,2}}? "
    rf"(?:{_JOIN})?{_TELL_ME}\b.* (?:when|if|once|as soon as) .+)"
)
# "Stop watch mode" is often heard as "stopwatch mode"
_STOP = re.compile(
    r"(?:you can |you may )?(?:(?:stop|end|exit|quit|cancel|finish|leave|close|disable|deactivate|"
    rf"turn off|switch off) ?)(?:{_MODE}|watching(?: mode| (?:{_SCREEN}|it|this|that|for (?:it|that)))?)"
    rf"(?: (?:right )?now)?|(?:turn|switch) {_MODE} off|{_MODE} off|"
    rf"(?:dont|do not) watch (?:{_SCREEN}|it)(?: any ?more| now)?"
)
# Only while something is being watched, when anything like "stop watching" must work
_STOP_LOOSELY = re.compile(
    r"(?:(?:you can|you may|i want you to|now) )*"
    r"(?:stop|stopped|end|exit|quit|cancel|finish|leave|close|disable|deactivate|turn off|switch off|"
    r"(?:dont|do not)(?! forget)) ?(?:\w+ ){0,3}?"
    r"(?:watch(?:ing|mode)?|monitoring|(?:an |your )?eye on|looking(?: at)?|(?:pictures?|screenshots?))\b.*|"
    r"(?:turn |switch )?(?:the )?watch(?:ing)?(?: mode)? off\b.*"
)
_STATUS = re.compile(
    rf"are you (?:still )?watching(?: (?:{_SCREEN}|it|anything|something))?|"
    rf"is {_MODE} (?:still )?(?:on|running|active)|what are you watching(?: for)?"
)
_WHEN = r"(?:when|whenever|once|until|till|if|in case|as soon as)"
_TOLD_WHEN = re.compile(rf"\b{_TELL_ME.replace(' ', chr(92) + 's+')}\b.*?\b{_WHEN}\s+(.+)", re.I)
_CONDITION = re.compile(rf"\b{_WHEN}\s+(.+)", re.I)
_LOOK_FOR = re.compile(r"\bfor\s+(?!me\b|(?:\w+\s+){1,3}(?:seconds?|minutes?|hours?)\b)(.+)", re.I)
_ANSWER_LEAD_IN = re.compile(rf"^(?:(?:look|watch|wait)\s+for|(?:{_TELL_ME}\s+)?{_WHEN})\s+", re.I)


def parse_watch_control(normalized: str, *, is_watching: bool = False) -> WatchCommand | None:
    """Return a command to stop, or a question about whether Jarvis is watching."""
    if _STOP.fullmatch(normalized) or (is_watching and _STOP_LOOSELY.fullmatch(normalized)):
        return WatchCommand("stop")
    return WatchCommand("status") if _STATUS.fullmatch(normalized) else None


def parse_watch_start(raw_transcript: str) -> WatchCommand | None:
    """Return a command to start watching, with what to look for if the user said it."""
    if not _START.fullmatch(normalize_transcript(raw_transcript)):
        return None
    return WatchCommand("start", _what(raw_transcript), raw_transcript.strip())


def answer_watch_question(raw_transcript: str) -> WatchCommand:
    """Read a whole reply as what to look for."""
    said = _tidy(raw_transcript)
    is_whole_command = parse_watch_start(raw_transcript) is not None
    what = (is_whole_command and _what(said)) or _tidy(_ANSWER_LEAD_IN.sub("", said)) or said
    if re.match(r"A |\w[a-z]", what):  # "An error" becomes "an error", but "PDF" stays
        what = what[0].lower() + what[1:]
    return WatchCommand("start", what, f"Tell me when you see this: {what}")


def _what(raw_transcript: str) -> str:
    match = (
        _TOLD_WHEN.search(raw_transcript)
        or _CONDITION.search(raw_transcript)
        or _LOOK_FOR.search(raw_transcript)
    )
    return _tidy(match.group(1)) if match else ""


def _tidy(text: str) -> str:
    text = re.sub(r",?\s*(?:please|(?:hey\s+)?jarvis)\s*[.!?]*\s*$", "", text.strip(), flags=re.I)
    return text.strip(" .,!?")
