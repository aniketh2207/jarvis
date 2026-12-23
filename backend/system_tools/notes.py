"""Quick notes and to-dos kept in the local database (₹0, no model call)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from backend.db.repository import JarvisRepository
from backend.system_tools.contracts import make_result

MAX_SPOKEN_TODOS = 5
SUMMARY_LIMIT = 50
_ARTICLES = frozenset({"a", "an", "the", "my"})

NoteAction = Literal[
    "add_note", "add_todo", "complete_todo", "list_todos", "read_last", "export", "summarize"
]


@dataclass(frozen=True)
class NoteCommand:
    action: NoteAction
    text: str = ""


def run_note_command(
    repository: JarvisRepository, command: NoteCommand, *, export_dir: Path | None = None
) -> dict[str, Any]:
    """Carry out a note command and return the strict JSON envelope."""
    if command.action in ("add_note", "add_todo"):
        return _add(repository, command)
    if command.action == "complete_todo":
        return _complete(repository, command.text)
    if command.action == "list_todos":
        return _list_todos(repository)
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
        return make_result("error", action, "What should I write down, sir?")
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


def _words(text: str) -> str:
    """Normalize text so spoken and saved wording can be compared."""
    from backend.router.normalizer import words_to_numbers  # The router package imports this module

    cleaned = re.sub(r"[^\w\s]", "", text.lower().replace("-", " "))
    return words_to_numbers(" ".join(w for w in cleaned.split() if w not in _ARTICLES))


def find_open_todos(repository: JarvisRepository, spoken: str) -> list[dict[str, Any]]:
    """Return open to-dos matching a list number or some of the words."""
    todos = repository.list_notes("todo")
    wanted = _words(spoken)
    if m := re.fullmatch(r"(?:number |item |to do )?(\d+)", wanted):
        index = int(m.group(1))
        return todos[index - 1 : index] if index >= 1 else []
    if exact := [t for t in todos if _words(t["text"]) == wanted]:
        return exact[:1]
    return [t for t in todos if wanted and set(wanted.split()) <= set(_words(t["text"]).split())]


def _complete(repository: JarvisRepository, spoken: str) -> dict[str, Any]:
    matches = find_open_todos(repository, spoken)
    if not matches:
        return make_result("error", "todo_complete", "I couldn't find that on your list, sir.")
    if len(matches) > 1:
        return make_result(
            "error", "todo_complete", f"{len(matches)} to-dos match that, sir. Say its number."
        )
    repository.complete_todo(matches[0]["id"])
    return make_result("ok", "todo_complete", "Marked as done, sir.")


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
    notes = repository.list_notes("note")
    lines += [f"- {n['created_at'][:10]}: {n['text']}" for n in notes] or ["None"]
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
