"""Recognises Chrome commands: profiles, well-known sites, searches and new tabs."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from backend.router.corrections import closest
from backend.router.normalizer import is_compound_command, normalize_transcript
from backend.system_tools.chrome import SITE_NAMES, SearchPlace

_SITE_MATCH = 0.85
_PROFILE_MATCH = 0.75
_IN_CHROME = r"(?: (?:in|on|with|using) (?:google )?chrome)"
_LEAD_IN = re.compile(
    r"^(?:(?:hey\s+)?jarvis|ok|okay|alright|please|just|(?:can|could|will|would) you)\b[\s,.]*", re.I
)
_SEARCH = (
    r"(?:(?:search|look up)(?: (?:google|(?:on )?the (?:web|internet)))?(?: for)?|google|look for)"
)
_SEARCHES: tuple[tuple[str, SearchPlace], ...] = (
    (rf"search (?:on |in )?you ?tube for (?P<query>.+?){_IN_CHROME}?", "YouTube"),
    (rf"{_SEARCH} (?P<query>.+?) (?:on|in) you ?tube{_IN_CHROME}?", "YouTube"),
    (r"search (?:on |in )?(?:google )?chrome for (?P<query>.+)", "Google"),
    (rf"{_SEARCH} (?P<query>.+?) (?:in|on|using) (?:google )?chrome", "Google"),
)
_NO_NICKNAME = re.compile(r"(?:incognito|guest|private)(?: mode)?")
_MORE_TO_DO = re.compile(
    r"\b(?:and|then|also) (?:open|close|quit|launch|start|run|stop|set|turn|switch|play|pause|mute|"
    r"unmute|lock|add|remind|take|make|increase|decrease|lower|raise|copy|read|tell)\b"
)


@dataclass(frozen=True)
class ChromeCommand:
    action: Literal[
        "open", "open_site", "search", "new_tab", "set_default", "forget_default",
        "read_profiles", "close_profile",
    ]
    profile: str | None = None  # As heard; None when no profile was named
    site: str | None = None  # A key of SITES
    query: str = ""
    place: SearchPlace = "Google"


def closest_profile(heard: str, nicknames: Iterable[str]) -> str | None:
    match = closest(heard, nicknames, _PROFILE_MATCH)
    # "Work 3" is close to "work 2" but surely another profile
    return match if match and re.findall(r"\d", match) == re.findall(r"\d", heard) else None


def parse_chrome_command(transcript: str, nicknames: Iterable[str]) -> ChromeCommand | None:
    """Match one whole command. `nicknames` may be named without the word "profile"."""
    names = list(nicknames)
    normalized = normalize_transcript(transcript)
    if is_compound_command(normalized):  # Only the words to search for may contain "and"
        return None if _MORE_TO_DO.search(normalized) else _parse_search(_clean(transcript), names)
    if command := _parse_default(normalized) or _parse_search(_clean(transcript), names):
        return command

    raw, heard = _split_profile(_clean(transcript), names)
    text = normalize_transcript(raw)
    profile = None if heard == "default" else heard
    if match := re.fullmatch(
        r"(?:close|quit|exit) (?:google chrome|chrome|(?:my |the )?(.+?) profile)", text
    ):
        closing = profile or match[1]
        return ChromeCommand("close_profile", profile=closing) if closing else None
    new_tab = rf"(?:open (?:up )?)?(?:an? )?new (?:chrome |browser )?tab{_IN_CHROME}?"
    if re.fullmatch(new_tab, text):
        return ChromeCommand("new_tab", profile=profile)
    if match := re.fullmatch(
        r"(?:open|launch|start|switch to|change to|use) (?:my |the )?(?:chrome )?(.+?)(?: chrome)? "
        rf"profile{_IN_CHROME}?",
        text,
    ):
        return ChromeCommand("open", profile=None if match[1] == "default" else match[1])
    match = re.fullmatch(
        rf"(?:open|launch|start|go to|take me to) (?:up )?(.+?)(?P<chrome>{_IN_CHROME})?", text
    )
    if match is None:
        return None
    if heard is not None and match[1] in ("chrome", "google chrome"):
        return ChromeCommand("open", profile=profile)
    if site := _find_site(match[1]):
        return ChromeCommand("open_site", profile=profile, site=site)
    if heard is not None or match["chrome"]:
        return ChromeCommand("open_site", profile=profile, site=None)
    return None


def _split_profile(raw: str, nicknames: list[str]) -> tuple[str, str | None]:
    """Take "in my work profile" off the end; return the rest and the name as heard."""
    # Setup saves "Mum's" as "mums", while speech recognition writes the apostrophe
    known = "|".join("['\u2019]?".join(map(re.escape, name)) for name in nicknames)
    match = re.search(
        r" (?:in|on|with|using|from|under) (?:my |the )?(?:"
        r"(?P<named>(?:[\w'\u2019]+ ){1,3}?)(?:chrome )?(?:profile|account)|"
        rf"(?P<bare>{_NO_NICKNAME.pattern}{'|' + known if known else ''})){_IN_CHROME}?$",
        raw,
        re.I,
    )
    if match is None:
        return raw, None
    return raw[: match.start()], normalize_transcript(match["named"] or match["bare"])


def _parse_default(text: str) -> ChromeCommand | None:
    kind = r"(?:(?:chrome )?profile|chrome account)"
    for pattern in (
        rf"(?:use|make|set) (?:my |the )?(?P<name>.+?) (?:{kind} )?(?:by default|(?:as |to )?"
        rf"(?:my |the )?default(?: {kind})?)",
        rf"(?:set|change|switch) my default {kind} to (?:my |the )?(?P<name>.+?)(?: {kind})?",
        rf"my default {kind} is (?:my |the )?(?P<name>.+?)(?: {kind})?",
    ):
        if match := re.fullmatch(pattern, text):
            # "Set the volume as default" is about something else
            if re.search(rf"\b{kind}\b", text):
                return ChromeCommand("set_default", profile=match["name"])
    if re.fullmatch(rf"(?:forget|clear|remove) my default {kind}", text):
        return ChromeCommand("forget_default")
    if re.fullmatch(
        rf"(?:whats|what is|which is) my (?:default|current) {kind}|"
        rf"(?:whats|what are|list|show|tell me) my (?:chrome )?profiles|"
        rf"(?:what|which) (?:chrome )?profiles do i have|which {kind} (?:do|are) you us(?:e|ing)",
        text,
    ):
        return ChromeCommand("read_profiles")
    return None


def _parse_search(raw: str, nicknames: list[str]) -> ChromeCommand | None:
    """Find the words to search for, spelled as they were heard ("C++")."""
    rest, heard = _split_profile(raw, nicknames)
    names_profile = bool(re.search(r"\bprofile\b", raw[len(rest) :], re.I))
    is_known = heard is not None and closest_profile(heard, nicknames) is not None
    if not is_known and not names_profile:  # "... from a bank account" belongs to the search
        rest, heard = raw, None
    profile = None if heard == "default" else heard
    for pattern, place in _SEARCHES:
        if match := re.fullmatch(pattern, rest, re.I):
            return ChromeCommand("search", profile, query=match["query"], place=place)
    # Without Chrome or YouTube it is a question Jarvis answers aloud, unless a profile is named
    if is_known and names_profile and (match := re.fullmatch(rf"{_SEARCH} (?P<query>.+)", rest, re.I)):
        return ChromeCommand("search", profile, query=match["query"])
    return None


def _clean(transcript: str) -> str:
    text = " ".join(transcript.split())
    while (stripped := _LEAD_IN.sub("", text)) != text:
        text = stripped
    return re.sub(r",? (?:please|jarvis)$", "", text.rstrip(" .!?"), flags=re.I)


def _find_site(name: str) -> str | None:
    key = re.sub(r"^the |(?: website| site| dot com|com)$", "", name).replace(" ", "")
    if key in SITE_NAMES:
        return SITE_NAMES[key]
    # "One drive" and "the C drive" are not Google Drive
    may_guess = len(key) > 4 and "drive" not in key
    match = closest(key, SITE_NAMES, _SITE_MATCH) if may_guess else None
    return SITE_NAMES[match] if match else None
