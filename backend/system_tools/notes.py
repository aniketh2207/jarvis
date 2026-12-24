"""Quick notes and to-dos kept in the local database (₹0, no model call)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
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
UNDO_SECONDS = 300.0
_ARTICLES = frozenset({"a", "an", "the", "my"})
_SAME_WORD = {"by": "buy", "bye": "buy", "bi": "buy", "buying": "buy", "bought": "buy"}
_TODO_MATCH = 0.75
# Words that say an errand was done rather than which one: "library visit", "I went to the library"
_FILLER = frozenset(
    "note notes about at to for of i ive have has been was is did go going goes went gone "
    "visit visits visited visiting visitation trip task thing".split()
)

THOSE = r"(?:those|these|them|both|that|this|it)"
_SEVERAL = re.compile(rf"{THOSE}(?: \d+)?|last \d+")
_ORDINALS = ("first", "second", "third", "fourth", "fifth")
_TIME = re.compile(r"\b\d{1,2}(?:[:.]\d{2})?\s*[ap]\.?\s?m\b\.?|\b\d{1,2}:\d{2}\b", re.I)
_NOT_FOUND = "I couldn't find that in your notes or to-dos, sir."

_Item = TypeVar("_Item")

NoteAction = Literal[
    "add_note",
    "add_todo",
    "complete_todo",
    "edit",
    "append",
    "delete",
    "undo",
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
    ids: tuple[int, ...] = ()  # Chosen by answering a question
    kind: str = ""  # "note", "todo" or "" when the user did not say which
    old_text: str = ""  # The part to replace; empty replaces all of it
    new_text: str = ""

    @property
    def is_vague(self) -> bool:
        """True for "delete it" or "delete number 2", which need a note mentioned just before."""
        return not self.kind and re.fullmatch(rf"{THOSE}(?: \w+)?|number \w+", self.text, re.I) is not None


@dataclass
class NoteMemory:
    """What "those two notes" and "undo that" refer to. Kept in memory only."""

    spoken_ids: tuple[int, ...] = ()
    undo_rows: list[dict[str, Any]] = field(default_factory=list)  # As they were before
    undo_added_id: int | None = None
    changed_at: float = 0.0

    def remember(self, rows: list[dict[str, Any]], *, added_id: int | None = None) -> None:
        self.undo_rows, self.undo_added_id, self.changed_at = rows, added_id, time.monotonic()


def run_note_command(
    repository: JarvisRepository,
    command: NoteCommand,
    *,
    export_dir: Path | None = None,
    show_text: bool = True,
    memory: NoteMemory | None = None,
) -> dict[str, Any]:
    """Carry out a note command and return the strict JSON envelope.

    With `show_text` off, no saved words are in the result, so the model can receive it.
    Deleting is not done here, because it needs a yes first: see `delete_notes`.
    """
    memory = memory or NoteMemory()
    if command.action in ("add_note", "add_todo"):
        return _add(repository, command, memory)
    if command.action == "complete_todo":
        return _complete(repository, command, memory, show_text=show_text)
    if command.action in ("edit", "append"):
        return _change(repository, command, memory)
    if command.action == "undo":
        return _undo(repository, memory)
    if command.action == "list_todos":
        return _list_todos(repository, memory)
    if command.action == "list_notes":
        return _list_notes(repository, memory)
    if command.action == "read_last":
        notes = repository.list_notes("note", newest_first=True, limit=1)
        memory.spoken_ids = _ids(notes)
        message = f"Your last note: {notes[0]['text']}" if notes else "You have no notes, sir."
        return make_result("ok", "note_read", message)
    if command.action == "export":
        return export_notes(repository, export_dir)
    return make_result("error", "notes", f"Unsupported note action '{command.action}'.")


def _ids(rows: list[dict[str, Any]]) -> tuple[int, ...]:
    return tuple(int(row["id"]) for row in rows)


def _add(
    repository: JarvisRepository, command: NoteCommand, memory: NoteMemory
) -> dict[str, Any]:
    is_todo = command.action == "add_todo"
    action = "todo_add" if is_todo else "note_add"
    if not command.text:
        return ask(action, "What should I write down, sir?", Question("note_text", command))
    kind = "todo" if is_todo else "note"
    repository.add_note(kind, command.text)
    memory.spoken_ids = _ids(repository.list_notes(kind, newest_first=True, limit=1))
    memory.remember([], added_id=memory.spoken_ids[0])
    return make_result("ok", action, "Added to your to-do list, sir." if is_todo else "Noted, sir.")


def _list_todos(repository: JarvisRepository, memory: NoteMemory) -> dict[str, Any]:
    todos = repository.list_notes("todo")
    memory.spoken_ids = _ids(todos)
    if not todos:
        return make_result("ok", "todo_list", "Your to-do list is empty, sir.")
    items = " ".join(f"{i}: {t['text']}." for i, t in enumerate(todos[:MAX_SPOKEN_TODOS], 1))
    extra = len(todos) - MAX_SPOKEN_TODOS
    more = f" And {extra} more." if extra > 0 else ""
    count = "1 to-do" if len(todos) == 1 else f"{len(todos)} to-dos"
    return make_result("ok", "todo_list", f"You have {count}, sir. {items}{more}")


def _list_notes(repository: JarvisRepository, memory: NoteMemory) -> dict[str, Any]:
    notes = repository.list_notes("note", newest_first=True)
    memory.spoken_ids = _ids(notes)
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


def _ask_which(
    action: str, command: NoteCommand, matches: list[dict[str, Any]], items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Ask which of several matches is meant, numbered as in the spoken list."""
    kind = "to-dos" if matches[0]["kind"] == "todo" else "notes"
    position = {item["id"]: i for i, item in enumerate(items, 1)}
    choices = tuple(Choice(m["id"], m["text"], position[m["id"]]) for m in matches)
    spoken = " ".join(f"{c.number}: {c.text}." for c in choices[:MAX_SPOKEN_TODOS])
    message = f"{len(matches)} {kind} match that, sir. {spoken} Which one?"
    return ask(action, message, Question("which_todo", command, choices))


def _by_ids(repository: JarvisRepository, ids: tuple[int, ...]) -> list[dict[str, Any]]:
    rows = [
        row for kind in ("todo", "note") for row in repository.list_notes(kind, include_done=True)
    ]
    return [row for row in rows if row["id"] in ids]


def _find_meant(
    repository: JarvisRepository, command: NoteCommand, memory: NoteMemory
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the notes a command is about, and the numbered list they are from."""
    if command.ids:
        rows = _by_ids(repository, command.ids)
        return rows, rows
    lists = {
        "todo": repository.list_notes("todo"),
        "note": repository.list_notes("note", newest_first=True),
    }
    items = lists[command.kind or "note"]
    wanted = _words(command.text)
    if wanted == "" and len(memory.spoken_ids) != 1:
        return items, items
    if m := re.fullmatch(rf"(?:{THOSE}(?: (\d+))?)?", wanted):
        rows = _by_ids(repository, memory.spoken_ids)
        count = 2 if wanted == "both" else int(m.group(1) or len(rows))
        return (rows, rows) if len(rows) == count else ([], [])
    if wanted in ("last", "latest", "newest", "most recent"):
        return sorted(items, key=lambda row: row["id"])[-1:], items
    if m := re.fullmatch(r"last (\d+)", wanted):
        return sorted(items, key=lambda row: row["id"])[-int(m.group(1)) :], items
    if m := re.fullmatch(r"(?:number |item )?(\d+)", wanted):
        if not command.kind and memory.spoken_ids:  # "Delete number 2" after a list was read out
            if heard := _by_ids(repository, memory.spoken_ids):
                items = lists[heard[0]["kind"]]
        index = int(m.group(1))
        return items[index - 1 : index] if index else [], items
    if wanted in _ORDINALS:
        index = _ORDINALS.index(wanted)
        return items[index : index + 1], items
    # What was named first, then the other list, because people mix up notes and to-dos
    for rows in (items, lists["note" if items is lists["todo"] else "todo"]):
        if matches := find_matching([(row, row["text"]) for row in rows], command.text):
            return matches, rows
    return [], []


def choose_to_delete(
    repository: JarvisRepository, command: NoteCommand, memory: NoteMemory
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the notes to delete and the question to ask, or none and what to say instead."""
    if command.text == "all" and not command.ids:
        kinds = (command.kind,) if command.kind else ("todo", "note")
        rows = [row for kind in kinds for row in repository.list_notes(kind, include_done=True)]
        what = {"todo": "to-dos", "note": "notes", "": "notes and to-dos"}[command.kind]
        if not rows:
            return [], make_result("ok", "note_delete", f"You have no {what}, sir.")
        question = f"Delete all your {what}, {len(rows)} in total, including finished ones?"
        return rows, make_result("ok", "note_delete", question)

    rows, items = _find_meant(repository, command, memory)
    if not rows:
        return [], make_result("error", "note_delete", _NOT_FOUND)
    meant_several = command.ids or _SEVERAL.fullmatch(_words(command.text))
    if len(rows) > 1 and not meant_several:
        return [], _ask_which("note_delete", command, rows, items)
    names = {"todo": "to-do", "note": "note"}
    kinds_found = {names[row["kind"]] for row in rows}
    kind = kinds_found.pop() if len(kinds_found) == 1 else "item"
    texts = " ".join(f"{row['text'].rstrip('.')}." for row in rows[:MAX_SPOKEN_NOTES])
    extra = f" And {len(rows) - MAX_SPOKEN_NOTES} more." if len(rows) > MAX_SPOKEN_NOTES else ""
    which = f"this {kind}" if len(rows) == 1 else f"these {len(rows)} {kind}s"
    return rows, make_result("ok", "note_delete", f"Delete {which}, sir? {texts}{extra}")


def delete_notes(
    repository: JarvisRepository, ids: tuple[int, ...], memory: NoteMemory
) -> dict[str, Any]:
    """Delete the notes the user has just said yes to."""
    rows = _by_ids(repository, ids)
    for row in rows:
        repository.delete_note(row["id"])
    memory.remember(rows)
    memory.spoken_ids = ()
    back = "it" if len(rows) == 1 else "them"
    return make_result("ok", "note_delete", f"Deleted, sir. Say 'undo that' to bring {back} back.")


def _change(
    repository: JarvisRepository, command: NoteCommand, memory: NoteMemory
) -> dict[str, Any]:
    """Change a note, or add to it, and say what it says now."""
    action = f"note_{command.action}"
    rows, items = _find_meant(repository, command, memory)
    if not rows:
        return make_result("error", action, _NOT_FOUND)
    if len(rows) > 1:
        if command.ids or _SEVERAL.fullmatch(_words(command.text)):
            return make_result("error", action, "One at a time please, sir.")
        return _ask_which(action, command, rows, items)
    row = rows[0]
    if not command.new_text:
        question = "What should I add, sir?" if command.action == "append" else "What should it say, sir?"
        return ask(action, question, Question("note_text", replace(command, ids=_ids(rows))))

    if command.action == "append":
        text: str | None = f"{row['text'].rstrip(' .,')}, {command.new_text}"
    else:
        text = _reworded(row["text"], command.old_text, command.new_text)
    if text is None:
        return make_result("error", action, "I couldn't find those words in it, sir. Nothing changed.")
    repository.change_note(row["id"], text)
    memory.remember(rows)
    memory.spoken_ids = _ids(rows)
    return make_result("ok", action, f"Changed, sir. It now says: {text}")


def _reworded(saved: str, old: str, new: str) -> str | None:
    """Replace `old` in the saved text, or all of it, or None if `old` is not in it."""
    new_time = re.sub(r"^(?:at|by)\s+", "", new, flags=re.I)
    just_a_time = _TIME.fullmatch(new_time) and len(_TIME.findall(saved)) == 1
    if just_a_time and _words(old) in ("", "time"):  # "Change the bank note to 4 pm"
        return _TIME.sub(lambda _m: new_time, saved)
    if not old:
        return new
    # "3 pm" also finds "3 p.m."
    letters = r"[\W_]*".join(re.escape(c) for c in old if c.isalnum())
    if not letters:
        return None
    end = r"\b\.?" if re.search(r"[ap][\W_]*m\W*$", old, re.I) else r"\b"
    changed, count = re.subn(rf"\b{letters}{end}", lambda _m: new, saved, count=1, flags=re.I)
    return changed if count else None


def _undo(repository: JarvisRepository, memory: NoteMemory) -> dict[str, Any]:
    nothing = not memory.undo_rows and memory.undo_added_id is None
    if nothing or time.monotonic() - memory.changed_at > UNDO_SECONDS:
        return make_result("ok", "note_undo", "There is no recent note change to undo, sir.")
    for row in memory.undo_rows:
        repository.restore_note(row)
    if memory.undo_added_id is not None:
        repository.delete_note(memory.undo_added_id)
    memory.spoken_ids = _ids(memory.undo_rows)
    memory.remember([])
    return make_result("ok", "note_undo", "Undone, sir. Your notes are as they were before.")


def _complete(
    repository: JarvisRepository, command: NoteCommand, memory: NoteMemory, *, show_text: bool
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
        if not show_text:
            return make_result("error", "todo_complete", f"{len(matches)} items match that, sir.")
        return _ask_which("todo_complete", command, matches, items)
    for item in matches:
        repository.complete_note(item["id"])
    memory.remember(matches)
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


def notes_for_summary(repository: JarvisRepository, memory: NoteMemory | None = None) -> str:
    """Return the newest open to-dos and notes as text, or "" when there are none."""
    todos = repository.list_notes("todo", newest_first=True, limit=SUMMARY_LIMIT)
    notes = repository.list_notes("note", newest_first=True, limit=SUMMARY_LIMIT)
    if memory is not None:
        memory.spoken_ids = _ids(todos + notes)
    lines = [f"To-do: {t['text']}" for t in todos] + [f"Note: {n['text']}" for n in notes]
    return "\n".join(lines)
