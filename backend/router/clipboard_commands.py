"""Recognises clipboard requests, such as "read my clipboard" or "rewrite my clipboard formally"."""

from __future__ import annotations

import re
from typing import Literal

ClipboardAction = Literal["read", "summarize", "rewrite", "restore"]

_CLIPBOARD = r"(?:my |the )?clip ?board"
_PATTERNS: tuple[tuple[ClipboardAction, str], ...] = (
    (
        "restore",
        rf"(?:restore|undo|put back|bring back) {_CLIPBOARD}(?: changes?)?|put {_CLIPBOARD} back",
    ),
    (
        "read",
        rf"(?:read|read out|read me|whats|what is|tell me whats)(?: (?:on|in))? {_CLIPBOARD}"
        r"(?: (?:out|to me|out loud|aloud))?",
    ),
    (
        "summarize",
        rf"(?:summari[sz]e|sum up|explain|give me a summary of)(?: (?:whats|the text))?(?: (?:on|in))?"
        rf" {_CLIPBOARD}(?: .*)?",
    ),
    (
        "rewrite",
        rf"(?:rewrite|re write|rephrase|reword|make|translate|shorten|improve|polish|correct|fix)"
        rf"(?: (?:the )?(?:text|grammar|spelling|tone))?(?: (?:on|in|of))? {_CLIPBOARD}(?: .*)?",
    ),
)


def parse_clipboard_command(normalized: str) -> ClipboardAction | None:
    for action, pattern in _PATTERNS:
        if re.fullmatch(pattern, normalized):
            return action
    return None
