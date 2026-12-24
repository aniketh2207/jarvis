"""Recognises "my location is Hyderabad", "what's my location" and "forget my location"."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

_LEAD_IN = re.compile(r"^(?:(?:hey\s+)?jarvis|ok|okay|alright|please|can you|could you)\b[\s,.]*", re.I)
_MY_LOCATION = r"my\s+(?:current\s+|home\s+)?(?:location|city)"
_SET = re.compile(
    rf"(?:(?:set|update|change|save)\s+{_MY_LOCATION}\s+(?:to|as)|{_MY_LOCATION}\s+is(?:\s+now)?)"
    r"\s+(?P<place>.+)",
    re.I,
)
_READ = re.compile(rf"(?:what(?:'s|s|\s+is)|tell\s+me)\s+{_MY_LOCATION}|where\s+am\s+i", re.I)
_FORGET = re.compile(rf"(?:forget|delete|remove|clear)\s+{_MY_LOCATION}", re.I)
# "My location is wrong" describes a problem rather than naming a place
_NOT_A_PLACE = re.compile(
    r"^(?:not|wrong|incorrect|private|secret|unknown|off|on|what|where|different|still|a|the(?! hague))\b", re.I
)
_MAX_PLACE_WORDS = 5


@dataclass(frozen=True)
class LocationCommand:
    action: Literal["set", "read", "forget"]
    place: str = ""


def parse_location_command(transcript: str) -> LocationCommand | None:
    """Work on the raw transcript, so the place keeps its spelling."""
    text = " ".join(transcript.replace("\u2019", "'").split())
    while (stripped := _LEAD_IN.sub("", text)) != text:
        text = stripped
    text = re.sub(r",?\s*(?:please|jarvis)?[\s.!?]*$", "", text, flags=re.I)
    if _READ.fullmatch(text):
        return LocationCommand("read")
    if _FORGET.fullmatch(text):
        return LocationCommand("forget")
    match = _SET.fullmatch(text)
    if match is None:
        return None
    place = match["place"].strip(" ,.")
    if _NOT_A_PLACE.match(place) or len(place.split()) > _MAX_PLACE_WORDS:
        return None
    return LocationCommand("set", place)
