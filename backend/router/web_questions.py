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
    r"(?:its|it is|is it) going to (?:be )?(?:rain|snow|sunny|hot|cold)\w*|"
    r"need an umbrella|chances? of (?:rain|snow)|how (?:hot|cold|warm) is it|"
    r"(?:latest|newest|current|live|todays?|recent) (?:\w+ ){0,3}"
    r"(?:score|price|version|rate|release|update|president|prime minister|ceo|champion|match|game|"
    r"result|event|model|episode|season)s?|"
    r"(?:stock|share|gold|petrol|fuel|bitcoin|crypto|silver) (?:price|rate)s?|exchange rate|"
    r"box office|(?:opening|total|worldwide) collections?|highest gross\w*|"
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
_FOLLOW_UP = re.compile(r"^(?:and|or|what about|how about|in|for)\b")

_HERE = re.compile(
    r"\b(?:(?:in|at|for|near|around|to|of|from) my (?:current )?(?:location|city|town|area|place)|"
    r"near me|around here|here)\b"
)
_WEATHER = re.compile(
    r"\b(?:weather|forecast|temperature|umbrella|rain\w*|snow\w*|sunny|hot|cold)\b"
)
# A weather question made only of these words names no place
_NO_PLACE_WORDS = frozenset(
    "what whats is the a an how hows like will would it be going to do does i need should take tell "
    "me give show check get about look up on in at for of web internet online current currently "
    "weather forecast temperature umbrella rain raining rainy snow snowing snowy sunny hot cold "
    "today todays tomorrow tomorrows tonight now right outside this next week weekend morning "
    "afternoon evening night later day days hey jarvis and please monday tuesday wednesday thursday "
    "friday saturday sunday so well then again but actually also can could you want know id im "
    "wondering let see if there any much very really looking looks feel feels feeling outdoors home "
    "where live am my location city degrees celsius report update sir its gonna expect expected chance".split()
)


def asks_about_here(normalized: str) -> bool:
    """Return True for "petrol price near me", or for the weather without a place."""
    if _HERE.search(normalized):
        return True
    words = [word for word in normalized.split() if not word.isdigit()]
    return bool(_WEATHER.search(normalized)) and set(words) <= _NO_PLACE_WORDS


def needs_web(normalized: str, *, just_answered: bool = False) -> bool:
    """Return True for a question that needs the web.

    `just_answered` is True shortly after a web answer, when "and tomorrow?" or the name of a
    place continues it.
    """
    if _ASKED_FOR.search(normalized):
        return True
    normalized = _HERE.sub("", normalized)  # "My city" does not make it about this PC
    if _LOCAL.search(normalized):
        return False
    if _CURRENT.search(normalized):
        return True
    words = len(normalized.split())
    return just_answered and (words <= 2 or (words <= 8 and bool(_FOLLOW_UP.search(normalized))))
