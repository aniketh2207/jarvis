"""Deterministic parser for note and to-do commands.

It works on the raw transcript, not the normalized one, so saved text keeps its wording.
"""

from __future__ import annotations

import re

from backend.system_tools.notes import THOSE, NoteCommand

_LEAD_IN = re.compile(
    r"^(?:(?:hey\s+)?jarvis\b|(?:ok|okay|alright|all\s+right)\b|please\b|kindly\b|(?:can|could|would|will)\s+you\b)[\s,.]*", re.I
)
# "to-do" is also heard as "two do", "to doos" or "to do do"
_TO = r"(?:to|two|too|2)"
_LIST = rf"(?:{_TO}[\s-]?do(?:o?'?s)?(?:\s+list)?|task\s+list)"
_ANY_LIST = rf"(?:\s+(?:on|in|from|off)\s+(?:my\s+|the\s+)?(?:{_LIST}|list))"
_MY = r"(?:my\s+|the\s+)?"
_KIND = r"(?P<kind>notes?|to-?dos?)"
_NUMBER = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
# One saved item: "the bank note", "my last to-do", "note 2", "the note about the bank"
_ITEM = (
    rf"{_MY}(?:(?P<text>.+?)\s+)?{_KIND}"
    rf"(?:\s+(?:number\s+)?(?P<number>{_NUMBER})|\s+(?:about|on|for|that\s+says|saying)\s+(?P<about>.+?))?"
)
_DELETE = r"(?:delete|remove|erase|get\s+rid\s+of|scratch)"
_EDIT = r"(?:change|edit|update|correct|modify)"
_DONE = r"(?:done|complete|completed|finished)"

# (pattern, action); a "text" group becomes the note's text.
_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"undo(?:\s+(?:that|it|this|the\s+(?:last\s+)?(?:change|deletion|edit)))?", "undo"),
    (r"(?:bring|put)\s+(?:it|that|them|those|my\s+notes?|the\s+notes?)\s+back", "undo"),
    (
        rf"(?:{_DELETE}|clear)\s+(?P<all>(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?"
        rf"(?:notes\s+and\s+(?:{_LIST}|to-?dos)|to-?dos\s+and\s+notes|notes|to-?dos|{_LIST}))",
        "delete",
    ),
    (
        rf"{_DELETE}\s+(?:all\s+(?:of\s+)?)?(?P<text>{THOSE}(?:\s+{_NUMBER})?)"
        rf"(?:\s+(?P<kind>notes?|to-?dos?))?(?:\s+(?:from|off|in)\s+{_MY}(?:{_LIST}|list|notes))?",
        "delete",
    ),
    (
        rf"{_DELETE}\s+{_MY}(?P<text>.+?)\s+(?:from|off|in)\s+{_MY}(?P<list>{_LIST}|list|notes)",
        "delete",
    ),
    (rf"{_DELETE}\s+{_ITEM}", "delete"),
    (rf"{_DELETE}\s+(?P<text>number\s+{_NUMBER})", "delete"),
    (rf"{_EDIT}\s+(?P<old>.+?)\s+to\s+(?P<new>.+?)\s+(?:in|on)\s+{_ITEM}", "edit"),
    (rf"{_EDIT}\s+{_ITEM}\s+from\s+(?P<old>.+?)\s+to\s+(?P<new>.+)", "edit"),
    (
        rf"{_EDIT}\s+{_ITEM}(?:\s+(?:to(?:\s+say)?|so\s+(?:that\s+)?it\s+says|with)\s+(?P<new>.+))?",
        "edit",
    ),
    (rf"(?:add|put|ad|and)\s+(?P<text>.+?)\s+(?:to|on|in|onto)\s+{_MY}{_LIST}", "add_todo"),
    (rf"(?:add|make|create)\s+(?:a\s+)?(?:new\s+)?to[\s-]?do(?:\s+to|\s*[:,])?\s+(?P<text>.+)", "add_todo"),
    (
        r"(?:make|take|add|write|create)\s+(?:down\s+)?(?:a\s+)?(?:quick\s+)?note"
        r"(?:\s+(?:that|to|of|saying)\b|\s*[:,])?(?:\s+(?P<text>.+))?",
        "add_note",
    ),
    (r"(?:add|put)\s+(?P<text>.+?)\s+(?:to|in)\s+(?:my|the)\s+notes", "add_note"),
    (rf"(?:add|append)\s+(?P<new>.+?)\s+to\s+{_ITEM}", "append"),
    (rf"add\s+(?:something\s+)?to\s+{_ITEM}", "append"),
    (r"note\s+(?:that|down)\b[\s,:]*(?P<text>.*)", "add_note"),
    (
        rf"(?:mark|marked|mask)[\s,]+(?P<text>.+?)\s+(?:as\s+|is\s+)?{_DONE}"
        rf"{_ANY_LIST}?(?:[\s,.]+mark(?:\s+(?:it|that))?)?",
        "complete_todo",
    ),
    # "The library has been visited, mark that as completed", also heard as "mark the desk completed"
    (
        rf"(?P<text>.+?)(?:\s+(?:is|are|has\s+been|have\s+been)\s+(?:{_DONE}|visited))?"
        rf"[\s,.;]+(?:and\s+|so\s+)?mark\s+(?:it|this|that|them|the\s+\w+)\s+(?:as\s+)?{_DONE}",
        "complete_todo",
    ),
    (
        rf"(?P<text>.+?)\s+(?:is|are|has\s+been|have\s+been)\s+(?:{_DONE}|visited)"
        r"[\s,.;]+(?:and\s+|so\s+)?mark\s+(?:it|this|that|them)",
        "complete_todo",
    ),
    (rf"(?:check|tick|cross)\s+off\s+(?P<text>.+?)(?:\s+(?:from|on)\s+{_MY}(?:{_LIST}|list))?", "complete_todo"),
    (rf"(?:check|tick|cross)\s+(?P<text>.+?)\s+off(?:\s+{_MY}(?:{_LIST}|list))?", "complete_todo"),
    (
        r"(?:what(?:'s|s|\s+is|\s+are)|read|read\s+me|read\s+out|list|show|show\s+me|check)\s+"
        rf"(?:(?:left\s+)?on\s+)?{_MY}{_LIST}",
        "list_todos",
    ),
    # Misheard: "what are mine to do's", "what am I to do do", "what are my 2D's"
    (
        r"what(?:'s|s|\s+is|\s+are|\s+am)?\s+(?:on\s+)?(?:(?:my|mine|the|i)\s+)?"
        rf"{_TO}[\s-]?(?:do[\s-]do'?s?|do+'?s|d'?s)",
        "list_todos",
    ),
    (
        r"(?:what(?:'s|s|\s+is|\s+was)|read|read\s+me|show|show\s+me)\s+"
        r"(?:my\s+|the\s+)?(?:last|latest|most\s+recent)\s+note",
        "read_last",
    ),
    (
        r"(?:what(?:'s|s|\s+is|\s+are)|read|read\s+me|read\s+out|list|show|show\s+me|check|"
        r"tell\s+me)\s+(?:in\s+)?(?:all\s+)?(?:of\s+)?(?:my|the)\s+(?:saved\s+)?notes",
        "list_notes",
    ),
    (rf"export\s+(?:all\s+)?{_MY}(?:notes(?:\s+and\s+{_LIST})?|{_LIST})", "export"),
    (
        r"(?:summari[sz]e|sum\s+up|give\s+me\s+a\s+summary\s+of)\s+(?:all\s+)?"
        rf"{_MY}(?:notes(?:\s+and\s+{_LIST})?|{_LIST})",
        "summarize",
    ),
)
_COMPILED = tuple((re.compile(pattern, re.I | re.S), action) for pattern, action in _PATTERNS)


def _kind_of(said: str) -> str:
    """Return which list was named, or "" for "my list" or both."""
    is_note = "note" in said.lower()
    is_todo = re.search(rf"{_LIST}|to-?do", said, re.I) is not None
    return "" if is_note == is_todo else ("note" if is_note else "todo")


def _tidy_todo(text: str) -> str:
    """Drop a repeated "to my" from the end, and fix "by milk"."""
    text = re.sub(r"(?:[\s,]+(?:to|on|in)\s+(?:my|the))+$", "", text, flags=re.I)
    return re.sub(r"^(?:by|bye|bi)\s", "buy ", text, flags=re.I)


def parse_note_command(transcript: str) -> NoteCommand | None:
    """Return the note command in a raw transcript, or None if it is something else."""
    text = " ".join(transcript.replace("\u2019", "'").split())
    while (stripped := _LEAD_IN.sub("", text)) != text:
        text = stripped
    text = re.sub(r",\s*(?:hey\s+)?jarvis\s*[.!?]*$", "", text, flags=re.I)
    text = re.sub(r"[\s,]*\bplease[.!?]*$", "", text, flags=re.I).rstrip(" .!?,")
    for pattern, action in _COMPILED:
        if match := pattern.fullmatch(text):
            found = {name: (part or "").strip(" ,.:") for name, part in match.groupdict().items()}
            content = found.get("number") or found.get("about") or found.get("text", "")
            if action == "add_todo":
                content = _tidy_todo(content)
            if found.get("all"):
                content = "all"
            return NoteCommand(
                action,  # type: ignore[arg-type]
                content,
                kind=_kind_of(found.get("kind") or found.get("list") or found.get("all") or ""),
                old_text=found.get("old", ""),
                new_text=found.get("new", ""),
            )
    return None
