"""Recognises questions about the screen, follow-ups about the same picture, and "copy that error"."""

from __future__ import annotations

import re
from typing import Literal

from backend.system_tools.screen import ScreenArea

_SCREEN = r"(?:my|the|this) (?:screen|display|monitor)"
_READ = r"(?:read|describe|explain|summari[sz]e|translate|analy[sz]e|look at|check)"
_ASK = rf"(?:{_READ}|whats|what|why|how|where|tell me|help|fix|see|understand|is there|who)"
_ABOUT_SCREEN = re.compile(
    rf"{_ASK}\b.* (?:on|in|at) {_SCREEN}(?: .*)?|{_READ} {_SCREEN}(?: .*)?|"
    rf"what (?:does|is) {_SCREEN} (?:say|show|saying|showing)|"
    r"what am i (?:looking at|seeing)|what do you see"
)
# "The error" is on screen too, but "the page" or "the code" may be about anything
_THING = (
    r"(?:(?:this|that) (?:error|warning|window|page|popup|pop up|dialog|code|message|article)|"
    r"the (?:error|warning|popup|pop up|dialog))(?: (?:message|box|window))?"
)
_ABOUT_WINDOW = re.compile(
    rf"(?:{_READ}|whats|what|why|how|where|tell me|help|fix|understand)\b(?: \w+){{0,6}}? {_THING}"
    r"(?: (?:mean|means|say|says|about|to me|for me|here))?"
)
# "What is the screen brightness" is about the display itself
_DISPLAY = re.compile(r"\bscreen (?:brightness|size|resolution|time|saver|timeout)\b")

_ORDINAL = r"(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|top|\d+(?:st|nd|rd|th))"
_SPOT = r"(?:line|row|column|paragraph|sentence|button|tab|icon|link|menu)"
_PART = rf"(?:(?:the |that |this )?{_ORDINAL} {_SPOT}|that {_SPOT}|(?:the )?(?:line|row|column|paragraph) \d+)"
_FOLLOW_UP_START = (
    r"(?:(?:and|so|but) )?(?:what|whats|why|how|who|whos|where|wheres|when|which|is|are|was|will|does|do|"
    r"did|can|should|read|explain|translate|summari[sz]e|describe|tell me|spell)\b"
)
# "What does the second line mean", but not "what is the last line of Hamlet"
_ABOUT_PART = re.compile(
    rf"{_FOLLOW_UP_START}(?: (?!an?\b)\w+){{0,4}}? {_PART}"
    r"(?: (?:mean|say|do|about|for|to me|for me|again|"
    r"aloud|out|out loud|there|here|in english|of (?:it|the (?:error|page|window|message|picture))))*"
)
_POINTS_BACK = re.compile(
    rf"{_FOLLOW_UP_START}(?: \w+)*? (?:(?:it|its|that|thats|these|those|they|them)\b.*|"
    r"this(?: (?:mean|do|say|for|about))?)"
)
_ASKS_MORE = re.compile(
    r"tell me more|(?:and )?what else(?: (?:does it (?:say|show)|is (?:there|on it)|can you see))?|"
    r"(?:and )?(?:what should|what do) i do(?: now| next)?|say (?:it|that) again"
)
# "What time is it" and "how long does it take" do not point back at anything
_EMPTY_IT = re.compile(
    r"\b(?:time|day|date|year|month|far|long|late|early) (?:is|was|will) it\b|\bit takes?\b|"
    r"\b(?:is|hows) it going\b|\b(?:is|was|will) it (?:going to )?(?:be )?(?:rain|snow|hot|cold|warm|"
    r"sunny|windy|humid|cloudy|foggy|late|early|today|tomorrow|\w+day\b|\d)|^tell me when\b|"
    r"\bmy (?:notes?|to ?dos?|calendar|timers?|reminders?|routines?|clip ?board|battery|location)\b"
)
_AND_THEN = re.compile(r" (?:and then|and|then) ")
_LONGEST_POINTING_BACK = 9  # Words; longer questions usually bring their own subject
_NEW_PICTURE = re.compile(
    rf"\b{_SCREEN}\b|"
    r"\bthis (?:error|warning|window|page|popup|pop up|dialog|code|message|article|text)\b"
)

_COPY_THING = (
    r"(?:error|warning|message|text|code|command|link|address|url|number|name|popup|pop up|dialog|"
    r"line|paragraph|sentence|title|heading)(?: (?:message|code|text|box))?"
)
_TO_CLIPBOARD = r"(?: (?:to|on|onto|into|in) (?:my |the )?clip ?board)"
_COPY_TARGET = (
    rf"(?P<part>{_PART})|(?:all )?(?:the|that|this) (?:(?:whole|full|entire|exact) )?{_COPY_THING}|"
    r"(?P<bare>it|that|this|everything)"
)
_COPY = re.compile(
    rf"(?:copy|put)(?: down)? (?:{_COPY_TARGET})(?P<screen> (?:on|from|in) {_SCREEN})?"
    rf"(?P<clipboard>{_TO_CLIPBOARD})?(?: for me)?"
)

_WATCH = re.compile(
    r"(?:(?:start|keep|continuously|constantly) )*(?:watch|watching|monitor|monitoring) "
    rf"(?:over )?{_SCREEN}(?: .*)?|(?:keep|have) an eye on {_SCREEN}(?: .*)?|"
    r"(?:(?:start|run|turn on|switch on|enable) )?(?:the )?(?:screen )?watch mode"
)


def asks_to_watch_screen(normalized: str) -> bool:
    """Return True for "watch my screen", which would need more than one picture."""
    return _WATCH.fullmatch(normalized) is not None


def parse_screen_question(normalized: str) -> ScreenArea | None:
    """Return which part of the screen a question is about, or None if it is not about it."""
    if _DISPLAY.search(normalized):
        return None
    if _ABOUT_SCREEN.fullmatch(normalized):
        return "screen"
    return "window" if _ABOUT_WINDOW.fullmatch(normalized) else None


def is_screen_follow_up(normalized: str, *, is_topic: bool) -> bool:
    """Return True for a question about the picture that was already sent.

    `is_topic` is True right after a screen question, when "how do I fix it" is about that too.
    """
    if _NEW_PICTURE.search(normalized) or _DISPLAY.search(normalized):
        return False
    parts = _AND_THEN.split(normalized)
    if not all(re.match(_FOLLOW_UP_START, part) for part in parts[1:]):
        return False  # "Explain that and open Chrome" also asks for something to be done
    if _ABOUT_PART.fullmatch(normalized):
        return True
    if not is_topic or _EMPTY_IT.search(normalized):
        return False
    if max(len(part.split()) for part in parts) > _LONGEST_POINTING_BACK:
        return False
    return bool(_ASKS_MORE.fullmatch(normalized) or _POINTS_BACK.fullmatch(normalized))


def parse_screen_copy(normalized: str, *, is_topic: bool) -> Literal["same"] | ScreenArea | None:
    """Return "same" to copy from the picture already sent, or which new one to take."""
    match = _COPY.fullmatch(normalized)
    if match is None or (normalized.startswith("put") and not match["clipboard"]):
        return None
    if match["screen"]:
        return "screen"
    if _NEW_PICTURE.search(normalized):
        return "window"
    if match["bare"] and not match["clipboard"] and not is_topic:
        return None  # "Copy that" may only mean "understood"
    return "same" if is_topic or match["part"] else "window"
