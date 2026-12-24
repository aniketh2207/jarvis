"""Decides locally which questions need current information from the web."""

from __future__ import annotations

import re

_ASKED_FOR = re.compile(
    r"^(?:search|google)\b(?! (?:chrome|drive|docs|my))|"
    r"\b(?:search|look|check) (?:(?:it|that|this|them) )?(?:up )?(?:on |in )?(?:the )?"
    r"(?:web|internet|online|google)\b|^look up\b"
)
_CURRENT = re.compile(
    r"\b(?:news|headlines|weather|forecast|temperature (?:in|at|outside)|"
    r"(?:is|will) it (?:be )?(?:rain|snow|sunny|hot|cold)\w*|"
    r"(?:latest|newest|current|live|todays?|recent) (?:\w+ ){0,3}"
    r"(?:score|price|version|rate|release|update|president|prime minister|ceo|champion|match|game|"
    r"result|event|model|episode|season)s?|"
    r"(?:stock|share|gold|petrol|fuel|bitcoin|crypto|silver) (?:price|rate)s?|exchange rate|"
    r"price of|who (?:won|is winning|is playing)|(?:score|result) of|"
    r"(?:release date|when (?:does|is|will) .+ (?:come out|release|released|launch))|"
    r"what(?:s| is) happening (?:in|with|at))\b"
)
# These are about this PC or ask it to do something, which a web request cannot do
_LOCAL = re.compile(
    r"^(?:open|close|set|turn|play|pause|stop|mute|lock|run|start|launch|add|remind|note|mark|"
    r"increase|decrease|switch)\b|\b(?:my|your) |\bjarvis\b|\b(?:clipboard|timer|screen)\b|"
    r"\b(?:and|then) (?:open|close|set|turn|play|pause|mute|lock|run|start|add|remind)\b"
)
_FOLLOW_UP = re.compile(r"^(?:and|what about|how about|in|for)\b")


def needs_web(normalized: str, *, just_answered: bool = False) -> bool:
    """Return True for a question that needs the web.

    `just_answered` is True shortly after a web answer, when "and tomorrow?" or the name of a
    place continues it.
    """
    if _ASKED_FOR.search(normalized):
        return True
    if _LOCAL.search(normalized):
        return False
    if _CURRENT.search(normalized):
        return True
    words = len(normalized.split())
    return just_answered and (words <= 2 or (words <= 8 and bool(_FOLLOW_UP.search(normalized))))
