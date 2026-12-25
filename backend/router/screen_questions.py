"""Recognises requests to look at the screen, such as "what's on my screen", or to watch it."""

from __future__ import annotations

import re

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
