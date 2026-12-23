"""Deterministic parser for note and to-do commands.

It works on the raw transcript, not the normalized one, so saved text keeps its wording.
"""

from __future__ import annotations

import re

from backend.system_tools.notes import NoteCommand

_LEAD_IN = re.compile(
    r"^(?:(?:hey\s+)?jarvis\b|please\b|kindly\b|(?:can|could|would|will)\s+you\b)[\s,.]*", re.I
)
_LIST = r"(?:to[\s-]?do(?:\s+list|s|'s)?|to[\s-]?dos\s+list|task\s+list)"
_MY = r"(?:my\s+|the\s+)?"

# (pattern, action); a "text" group becomes the note's text.
_PATTERNS: tuple[tuple[str, str], ...] = (
    (rf"(?:add|put)\s+(?P<text>.+?)\s+(?:to|on|in|onto)\s+{_MY}{_LIST}", "add_todo"),
    (rf"(?:add|make|create)\s+(?:a\s+)?(?:new\s+)?to[\s-]?do(?:\s+to|\s*[:,])?\s+(?P<text>.+)", "add_todo"),
    (
        r"(?:make|take|add|write|create)\s+(?:down\s+)?(?:a\s+)?(?:quick\s+)?note"
        r"(?:\s+(?:that|to|of|saying)\b|\s*[:,])?(?:\s+(?P<text>.+))?",
        "add_note",
    ),
    (r"note\s+(?:that|down)\b[\s,:]*(?P<text>.*)", "add_note"),
    (
        r"mark\s+(?P<text>.+?)\s+(?:as\s+)?(?:done|complete|completed|finished)"
        rf"(?:\s+(?:on|in)\s+{_MY}{_LIST})?",
        "complete_todo",
    ),
    (rf"(?:check|tick|cross)\s+off\s+(?P<text>.+?)(?:\s+(?:from|on)\s+{_MY}(?:{_LIST}|list))?", "complete_todo"),
    (rf"(?:check|tick|cross)\s+(?P<text>.+?)\s+off(?:\s+{_MY}(?:{_LIST}|list))?", "complete_todo"),
    (
        r"(?:what(?:'s|s|\s+is|\s+are)|read|read\s+me|read\s+out|list|show|show\s+me|check)\s+"
        rf"(?:(?:left\s+)?on\s+)?{_MY}{_LIST}",
        "list_todos",
    ),
    (
        r"(?:what(?:'s|s|\s+is|\s+was)|read|read\s+me|show|show\s+me)\s+"
        r"(?:my\s+|the\s+)?(?:last|latest|most\s+recent)\s+note",
        "read_last",
    ),
    (rf"export\s+(?:all\s+)?{_MY}(?:notes(?:\s+and\s+{_LIST})?|{_LIST})", "export"),
    (
        r"(?:summari[sz]e|sum\s+up|give\s+me\s+a\s+summary\s+of)\s+(?:all\s+)?"
        rf"{_MY}(?:notes(?:\s+and\s+{_LIST})?|{_LIST})",
        "summarize",
    ),
)
_COMPILED = tuple((re.compile(pattern, re.I | re.S), action) for pattern, action in _PATTERNS)


def parse_note_command(transcript: str) -> NoteCommand | None:
    """Return the note command in a raw transcript, or None if it is something else."""
    text = " ".join(transcript.replace("\u2019", "'").split())
    while (stripped := _LEAD_IN.sub("", text)) != text:
        text = stripped
    text = re.sub(r"[\s,]*\bplease[.!?]*$", "", text, flags=re.I).rstrip(" .!?,")
    for pattern, action in _COMPILED:
        if match := pattern.fullmatch(text):
            content = (match.groupdict().get("text") or "").strip(" ,.:")
            return NoteCommand(action, content)  # type: ignore[arg-type]
    return None
