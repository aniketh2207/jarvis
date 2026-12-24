"""Quick notes and to-dos kept in the local database (₹0, no model call)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal, TypeVar

from backend.db.repository import JarvisRepository
from backend.system_tools.contracts import make_result
from backend.system_tools.questions import Choice, Question, ask

MAX_SPOKEN_TODOS = 5
MAX_SPOKEN_NOTES = 5
SUMMARY_LIMIT = 50
_ARTICLES = frozenset({"a", "an", "the", "my"})
_SAME_WORD = {"by": "buy", "bye": "buy", "bi": "buy", "buying": "buy", "bought": "buy"}
_TODO_MATCH = 0.75
# Words that say an errand was done rather than which one: "library visit", "I went to the library"
_FILLER = frozenset(
    "note notes about at to for of i ive have has been was is did go going goes went gone "
    "visit visits visited visiting visitation trip task thing".split()
)

_Item = TypeVar("_Item")

NoteAction = Literal[
    "add_note",
    "add_todo",
    "complete_todo",
    "list_todos",
    "list_notes",
    "read_last",
    "export",
    "summarize",
]


@dataclass(frozen=True)
class NoteCommand:
    action: NoteAction
    text: str = ""
    ids: tuple[int, ...] = ()  # To-dos chosen by answering a question


def run_note_command(
    repository: JarvisRepository,
    command: NoteCommand,
    *,
    export_dir: Path | None = None,
    show_text: bool = True,
) -> dict[str, Any]:
    """Carry out a note command and return the strict JSON envelope.

    With `show_text` off, no saved words are in the result, so the model can receive it.
    """
    if command.action in ("add_note", "add_todo"):
        return _add(repository, command)
    if command.action == "complete_todo":
        return _complete(repository, command, show_text=show_text)
    if command.action == "list_todos":
        return _list_todos(repository)
    if command.action == "list_notes":
        return _list_notes(repository)
    if command.action == "read_last":
        notes = repository.list_notes("note", newest_first=True, limit=1)
        message = f"Your last note: {notes[0]['text']}" if notes else "You have no notes, sir."
        return make_result("ok", "note_read", message)
    if command.action == "export":
        return export_notes(repository, export_dir)
    return make_result("error", "notes", f"Unsupported note action '{command.action}'.")


def _add(repository: JarvisRepository, command: NoteCommand) -> dict[str, Any]:
    is_todo = command.action == "add_todo"
    action = "todo_add" if is_todo else "note_add"
    if not command.text:
        return ask(action, "What should I write down, sir?", Question("note_text", command))
    repository.add_note("todo" if is_todo else "note", command.text)
    return make_result("ok", action, "Added to your to-do list, sir." if is_todo else "Noted, sir.")


def _list_todos(repository: JarvisRepository) -> dict[str, Any]:
    todos = repository.list_notes("todo")
    if not todos:
        return make_result("ok", "todo_list", "Your to-do list is empty, sir.")
    items = " ".join(f"{i}: {t['text']}." for i, t in enumerate(todos[:MAX_SPOKEN_TODOS], 1))
    extra = len(todos) - MAX_SPOKEN_TODOS
    more = f" And {extra} more." if extra > 0 else ""
    count = "1 to-do" if len(todos) == 1 else f"{len(todos)} to-dos"
    return make_result("ok", "todo_list", f"You have {count}, sir. {items}{more}")


def _list_notes(repository: JarvisRepository) -> dict[str, Any]:
    notes = repository.list_notes("note", newest_first=True)
    if not notes:
        return make_result("ok", "note_list", "You have no notes, sir.")
    items = " ".join(f"{i}: {n['text']}." for i, n in enumerate(notes[:MAX_SPOKEN_NOTES], 1))
    extra = len(notes) - MAX_SPOKEN_NOTES
    more = f" And {extra} older." if extra > 0 else ""
    count = "1 note" if len(notes) == 1 else f"{len(notes)} notes"
    return make_result("ok", "note_list", f"You have {count}, sir. {items}{more}")


def _words(text: str) -> str:
    """Normalize text so spoken and saved wording can be compared."""
    from backend.router.normalizer import words_to_numbers  # The router package imports this module

    cleaned = re.sub(r"[^\w\s]", "", text.lower().replace("-", " "))
    words = [_SAME_WORD.get(w, w) for w in cleaned.split() if w not in _ARTICLES]
    return words_to_numbers(" ".join(words))


def find_open_todos(repository: JarvisRepository, spoken: str) -> list[dict[str, Any]]:
    """Return open to-dos matching a list number or some of the words."""
    todos = repository.list_notes("todo")
    wanted = _words(spoken)
    if m := re.fullmatch(r"(?:number |item |to do )?(\d+)", wanted):
        index = int(m.group(1))
        return todos[index - 1 : index] if index >= 1 else []
    return find_matching([(t, t["text"]) for t in todos], spoken)


def _find_open(
    repository: JarvisRepository, spoken: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the matches and the list they are from: to-dos, or notes if no to-do matches."""
    if todos := find_open_todos(repository, spoken):
        return todos, repository.list_notes("todo")
    notes = repository.list_notes("note", newest_first=True)
    return find_matching([(n, n["text"]) for n in notes], spoken), notes


def find_matching(items: list[tuple[_Item, str]], spoken: str) -> list[_Item]:
    """Return the items whose text is, contains, or sounds close to the spoken words."""
    wanted = _words(spoken)
    if exact := [item for item, text in items if _words(text) == wanted]:
        return exact[:1]
    words = [w for w in wanted.split() if w not in _FILLER] or wanted.split()
    if not words:
        return []
    if matches := [item for item, text in items if set(words) <= set(_words(text).split())]:
        return matches
    scores = [(_closeness(words, _words(text).split()), item) for item, text in items]
    return [item for score, item in scores if score >= _TODO_MATCH]


def _closeness(wanted: list[str], saved: list[str]) -> float:
    """Return how well each wanted word is found among the saved ones, from 0 to 1."""
    if not saved:
        return 0.0
    best = [max(SequenceMatcher(None, w, s).ratio() for s in saved) for w in wanted]
    return sum(best) / len(best)


def _complete(
    repository: JarvisRepository, command: NoteCommand, *, show_text: bool
) -> dict[str, Any]:
    if command.ids:
        items = repository.list_notes("todo") + repository.list_notes("note")
        matches = [item for item in items if item["id"] in command.ids]
    else:
        matches, items = _find_open(repository, command.text)
    if not matches:
        return make_result(
            "error", "todo_complete", "I couldn't find that in your to-dos or notes, sir."
        )
    if len(matches) > 1 and not command.ids:
        kind = "to-dos" if matches[0]["kind"] == "todo" else "notes"
        message = f"{len(matches)} {kind} match that, sir."
        if not show_text:
            return make_result("error", "todo_complete", message)
        position = {t["id"]: i for i, t in enumerate(items, 1)}
        choices = tuple(Choice(t["id"], t["text"], position[t["id"]]) for t in matches)
        spoken = " ".join(f"{c.number}: {c.text}." for c in choices[:MAX_SPOKEN_TODOS])
        return ask(
            "todo_complete",
            f"{message} {spoken} Which one?",
            Question("which_todo", command, choices),
        )
    for item in matches:
        repository.complete_note(item["id"])
    what = f": {', '.join(t['text'] for t in matches)}" if show_text else ""
    return make_result("ok", "todo_complete", f"Marked as done, sir{what}.")


def export_notes(
    repository: JarvisRepository, export_dir: Path | None, *, now: datetime | None = None
) -> dict[str, Any]:
    """Write all notes and to-dos to a new Markdown file in the configured folder."""
    if export_dir is None:
        return make_result(
            "error", "notes_export", "Set NOTES_EXPORT_DIR in the .env file first, sir."
        )
    stamp = now or datetime.now()
    lines = [f"# Jarvis notes, {stamp:%Y-%m-%d %H:%M}", "", "## To-dos", ""]
    todos = repository.list_notes("todo", include_done=True)
    lines += [f"- [{'x' if t['done_at'] else ' '}] {t['text']}" for t in todos] or ["None"]
    lines += ["", "## Notes", ""]
    notes = repository.list_notes("note", include_done=True)
    lines += [
        f"- {n['created_at'][:10]}: {n['text']}{' (done)' if n['done_at'] else ''}" for n in notes
    ] or ["None"]
    path = export_dir / f"jarvis-notes-{stamp:%Y-%m-%d-%H%M%S}.md"
    try:
        export_dir.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:  # Never overwrite an earlier export
            file.write("\n".join(lines) + "\n")
    except OSError as exc:
        return make_result("error", "notes_export", f"I couldn't write the notes file: {exc}")
    return make_result("ok", "notes_export", "Notes exported, sir.", {"path": str(path)})


def notes_for_summary(repository: JarvisRepository) -> str:
    """Return the newest open to-dos and notes as text, or "" when there are none."""
    todos = repository.list_notes("todo", newest_first=True, limit=SUMMARY_LIMIT)
    notes = repository.list_notes("note", newest_first=True, limit=SUMMARY_LIMIT)
    lines = [f"To-do: {t['text']}" for t in todos] + [f"Note: {n['text']}" for n in notes]
    return "\n".join(lines)
