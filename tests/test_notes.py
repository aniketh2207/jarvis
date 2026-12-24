"""Tests for notes and to-dos: parsing, storage, privacy, export and retention."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.tool_registry import ToolExecutor
from backend.brain.vertex_client import VertexBrainClient
from backend.config import load_settings
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router.fast_path import FastPathRouter
from backend.router.note_commands import parse_note_command
from backend.system_tools.contracts import ConfirmationGate
from backend.system_tools.notes import NoteCommand, export_notes

SECRET = "the locker code is Zebra-42"


class _Jarvis:
    """The real router, model client and executor with a fake model and voice."""

    def __init__(self, tmp_path: Path, export_dir: Path | None = None) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        gate = ConfirmationGate()
        self.router = FastPathRouter(
            repository=self.repo, confirmation_gate=gate, notes_export_dir=export_dir
        )
        self.executor = ToolExecutor(repository=self.repo, confirmation_gate=gate)
        self.sent: list[tuple[str, Any]] = []
        self.instructions: list[str] = []
        self.spoken: list[str] = []
        jarvis = self

        class _Models:
            def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
                jarvis.sent.append((str(contents), config.tools))
                jarvis.instructions.append(config.system_instruction)
                return SimpleNamespace(
                    text="Summary with Zebra, sir.", function_calls=[], candidates=[], usage_metadata=None
                )

            def generate_content_stream(self, **request: Any) -> Any:
                yield self.generate_content(**request)

        self.brain = VertexBrainClient(
            repository=self.repo,
            circuit_breaker=DailyCircuitBreaker(self.repo, daily_cap=20),
            tool_executor=self.executor,
            client=SimpleNamespace(models=_Models()),
        )

    def say(self, transcript: str) -> str:
        def speak(text: Any, **_kw: Any) -> Any:
            self.spoken.append(text if isinstance(text, str) else " ".join(text))
            return SimpleNamespace(
                chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0
            )

        process_transcript(
            transcript=transcript,
            stt_ms=0.0,
            wake_label="test",
            repo=self.repo,
            brain=self.brain,
            tts=SimpleNamespace(free_tier_limit=1, speak=speak),  # type: ignore[arg-type]
            fast_path=self.router,
        )
        return self.spoken[-1]


@pytest.fixture
def jarvis(tmp_path: Path) -> _Jarvis:
    return _Jarvis(tmp_path)


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        (
            "Hey Jarvis, note that Sam's flight lands at 5:30.",
            NoteCommand("add_note", "Sam's flight lands at 5:30"),
        ),
        (
            "Take a note: buy milk and then call Priya",
            NoteCommand("add_note", "buy milk and then call Priya"),
        ),
        ("take a note", NoteCommand("add_note")),
        ("Add milk and eggs to my to-do list, please.", NoteCommand("add_todo", "milk and eggs")),
        ("What's on my to-do list?", NoteCommand("list_todos")),
        ("What are my to-dos?", NoteCommand("list_todos")),
        ("Mark buy milk as done.", NoteCommand("complete_todo", "buy milk")),
        ("cross buy milk off my list", NoteCommand("complete_todo", "buy milk")),
        ("Read my last note.", NoteCommand("read_last")),
        ("What are my notes?", NoteCommand("list_notes")),
        ("Read all my notes", NoteCommand("list_notes")),
        ("what's in my notes", NoteCommand("list_notes")),
        ("Export my notes.", NoteCommand("export")),
        ("Summarize my notes", NoteCommand("summarize")),
        ("add 5 minutes to the timer", None),
        ("add milk to my to-do list and open notepad", None),
        ("what are my reminders", None),
        ("take a break", None),
    ],
)
def test_parse_note_command(spoken: str, expected: NoteCommand | None) -> None:
    assert parse_note_command(spoken) == expected


def test_add_list_and_complete_todos(jarvis: _Jarvis) -> None:
    assert jarvis.say("what are my to-dos") == "Your to-do list is empty, sir."
    jarvis.say("add Buy two apples to my to-do list")
    jarvis.say("add buy milk to my to-do list")
    assert jarvis.say("what are my to-dos") == (
        "You have 2 to-dos, sir. 1: Buy two apples. 2: buy milk."
    )
    assert jarvis.say("mark buy done") == (
        "2 to-dos match that, sir. 1: Buy two apples. 2: buy milk. Which one?"
    )
    assert jarvis.say("mark the apples as done") == "Marked as done, sir: Buy two apples."
    assert jarvis.say("mark number one done") == "Marked as done, sir: buy milk."
    assert "couldn't find" in jarvis.say("mark number three done")
    assert jarvis.repo.list_notes("todo") == []
    assert jarvis.sent == []


@pytest.mark.parametrize(
    "heard",
    ["What am I to do do?", "What are mine to do's?", "What are my 2D's?", "What are my to-doos?"],
)
def test_misheard_todo_list(heard: str) -> None:
    assert parse_note_command(heard) == NoteCommand("list_todos")


@pytest.mark.parametrize(
    "spoken", ["What am I to do?", "what do I do", "what is a to do list app", "what are my duties"]
)
def test_other_questions_are_not_the_todo_list(spoken: str) -> None:
    assert parse_note_command(spoken) is None


@pytest.mark.parametrize(
    "heard", ["add buy milk to my, to my to-do list", "Add by milk to my two-do list."]
)
def test_misheard_todo_is_saved_cleanly(heard: str) -> None:
    assert parse_note_command(heard) == NoteCommand("add_todo", "buy milk")


@pytest.mark.parametrize(
    "heard",
    [
        "Can you mark buying milk as done in my list?",
        "Mark by milk done.",
        "mask buy milk done",
        "mark by milks done",
    ],
)
def test_misheard_todo_is_completed(jarvis: _Jarvis, heard: str) -> None:
    jarvis.repo.add_note("todo", "buy milk to my")  # Saved before the fix
    jarvis.repo.add_note("todo", "call the bank")
    assert jarvis.say(heard) == "Marked as done, sir: buy milk to my."


@pytest.mark.parametrize(
    ("answer", "left"),
    [
        ("number two", ["buy apples"]),
        ("the first one", ["buy milk"]),
        ("the milk one", ["buy apples"]),
        ("both", []),
        ("never mind", ["buy apples", "buy milk"]),
    ],
)
def test_answer_which_todo(jarvis: _Jarvis, answer: str, left: list[str]) -> None:
    jarvis.repo.add_note("todo", "buy apples")
    jarvis.repo.add_note("todo", "buy milk")
    jarvis.say("mark buy done")
    jarvis.say(answer)
    assert [t["text"] for t in jarvis.repo.list_notes("todo")] == left


def test_answer_what_to_write_down(jarvis: _Jarvis) -> None:
    assert jarvis.say("take a note") == "What should I write down, sir?"
    assert jarvis.say(f"{SECRET}.") == "Noted, sir."
    assert jarvis.repo.list_notes("note")[0]["text"] == SECRET
    assert "Zebra" not in str(jarvis.repo.list_recent_interactions(10))
    assert jarvis.sent == []


def test_a_command_instead_of_the_note_is_run(jarvis: _Jarvis) -> None:
    jarvis.say("take a note")
    assert jarvis.say("what are my to-dos") == "Your to-do list is empty, sir."
    assert jarvis.repo.list_notes("note") == []
    assert not jarvis.router.awaiting_answer


@pytest.mark.parametrize(
    "heard",
    [
        "Mark library visitation done",
        "mark the library as done",
        "Library has been visited, mark the desk completed.",
        "Mark, library visitation is completed. Mark.",
        "Library visitation is completed, mark that.",
        "I went to the library, mark that as done",
        "mark my note about the library as done",
    ],
)
def test_a_note_can_be_marked_done(jarvis: _Jarvis, heard: str) -> None:
    jarvis.repo.add_note("note", "the printer is upstairs")
    jarvis.repo.add_note("note", "Go to the library at 5 p.m")
    assert jarvis.say(heard) == "Marked as done, sir: Go to the library at 5 p.m."
    assert "library" not in jarvis.say("what are my notes")
    assert "library" not in str(jarvis.router.notes_to_summarize("summarize my notes"))
    assert jarvis.sent == []


def test_todos_come_before_notes_and_several_notes_ask(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "library closes at 4")
    jarvis.repo.add_note("note", "library card is in the drawer")
    jarvis.repo.add_note("todo", "call the library")
    assert jarvis.say("mark library done") == "Marked as done, sir: call the library."
    assert jarvis.say("mark library done") == (
        "2 notes match that, sir. 1: library card is in the drawer. 2: library closes at 4. Which one?"
    )
    assert jarvis.say("number two") == "Marked as done, sir: library closes at 4."
    assert len(jarvis.repo.list_notes("note")) == 1


def test_unrelated_words_complete_nothing(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("todo", "buy milk")
    assert "couldn't find" in jarvis.say("mark water the plants done")


def test_long_todo_list_is_shortened_aloud(jarvis: _Jarvis) -> None:
    for i in range(7):
        jarvis.repo.add_note("todo", f"task {i}")
    assert jarvis.say("read my to-do list").endswith("And 2 more.")


def test_note_text_stays_out_of_history_memory_and_audit_log(jarvis: _Jarvis) -> None:
    jarvis.say(f"note that {SECRET}")
    assert jarvis.say("read my last note") == f"Your last note: {SECRET}"
    jarvis.say(f"add {SECRET} to my to-do list")
    jarvis.say(f"mark {SECRET} and more done")  # Fails, and must not log the words either

    stored = str(jarvis.repo.list_recent_interactions(50)) + str(
        jarvis.repo.list_recent_tool_calls(50)
    )
    assert "Zebra" not in stored
    jarvis.say("what is the capital of France")
    assert len(jarvis.sent) == 1 and "Zebra" not in jarvis.sent[0][0]


def test_model_can_write_but_never_read_notes(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("todo", SECRET)
    for op in ("list_todos", "list_notes", "read_last", "export", "summarize"):
        result = jarvis.executor.execute("write_note", {"operation": op, "text": ""})
        assert result["status"] == "error" and "Zebra" not in str(result)
    missed = jarvis.executor.execute(
        "write_note", {"operation": "complete_todo", "text": "something else"}
    )
    assert "Zebra" not in str(missed)
    jarvis.repo.add_note("todo", f"{SECRET} too")
    for spoken in ("locker", "locker too"):  # Two matches, then one
        found = jarvis.executor.execute(
            "write_note", {"operation": "complete_todo", "text": spoken}
        )
        assert "Zebra" not in str(found)
    assert found["status"] == "ok"
    for query in ("recent_interactions", "errors", "workspaces", "cost_summary", "recent_costs"):
        assert "Zebra" not in str(jarvis.executor.execute("read_database", {"query_type": query}))

    added = jarvis.executor.execute("write_note", {"operation": "add_todo", "text": "call mom"})
    assert added["status"] == "ok"
    assert len(jarvis.repo.list_notes("todo")) == 2


def test_summary_is_the_only_way_notes_reach_the_model(jarvis: _Jarvis) -> None:
    assert jarvis.say("summarize my notes") == "You have no notes to summarize, sir."
    assert jarvis.sent == []

    jarvis.repo.add_note("note", SECRET)
    jarvis.say("summarize my notes")
    contents, tools = jarvis.sent[0]
    assert "Zebra" in contents
    assert tools is None  # Text inside a note cannot trigger an action
    assert "no tools" not in jarvis.instructions[0]  # Not told to refuse, as for other requests

    jarvis.say("what did you just say")  # Neither the notes nor the summary are sent again
    assert "Zebra" not in jarvis.sent[1][0]
    assert "no tools" in jarvis.instructions[1]


def test_reading_all_notes_stays_local(jarvis: _Jarvis) -> None:
    assert jarvis.say("what are my notes") == "You have no notes, sir."
    for number in range(1, 7):
        jarvis.repo.add_note("note", f"note {number}")
    assert jarvis.say("what are my notes") == (
        "You have 6 notes, sir. 1: note 6. 2: note 5. 3: note 4. 4: note 3. 5: note 2. "
        "And 1 older."
    )
    assert jarvis.sent == []
    assert "note 6" not in str(jarvis.repo.list_recent_interactions(50))


def test_a_note_cancels_a_pending_confirmation(jarvis: _Jarvis) -> None:
    jarvis.say("close chrome")
    jarvis.say("note that yes")
    assert jarvis.router.confirmation_gate.get_active() is None


def test_export_writes_a_new_file_each_time(tmp_path: Path) -> None:
    folder = tmp_path / "exports"
    jarvis = _Jarvis(tmp_path, export_dir=folder)
    jarvis.repo.add_note("note", "Café opens at 9", created_at="2026-12-01T00:00:00.000Z")
    jarvis.say("add buy milk to my to-do list")
    jarvis.say("add call mom to my to-do list")
    jarvis.say("mark buy milk done")
    assert jarvis.say("export my notes") == "Notes exported, sir."

    text = next(folder.glob("*.md")).read_text(encoding="utf-8")
    assert "- [x] buy milk" in text and "- [ ] call mom" in text
    assert "- 2026-12-01: Café opens at 9" in text

    moment = datetime(2026, 12, 23, 10, 0)
    assert export_notes(jarvis.repo, folder, now=moment)["status"] == "ok"
    assert export_notes(jarvis.repo, folder, now=moment)["status"] == "error"  # No overwrite


def test_export_needs_a_folder(jarvis: _Jarvis) -> None:
    assert "NOTES_EXPORT_DIR" in jarvis.say("export my notes")


def test_retention_keeps_open_todos(jarvis: _Jarvis) -> None:
    old = "2026-10-01T00:00:00.000Z"
    jarvis.repo.add_note("note", "old note", created_at=old)
    jarvis.repo.add_note("todo", "old open", created_at=old)
    jarvis.repo.add_note("todo", "old done", created_at=old)
    jarvis.repo.complete_note(3, done_at=old)
    jarvis.repo.add_note("note", "new note", created_at="2026-12-22T00:00:00.000Z")

    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    assert jarvis.repo.delete_old_notes(0, now=now) == 0
    assert jarvis.repo.delete_old_notes(30, now=now) == 2
    assert [n["text"] for n in jarvis.repo.list_notes("note")] == ["new note"]
    assert [t["text"] for t in jarvis.repo.list_notes("todo", include_done=True)] == ["old open"]


def test_note_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTES_EXPORT_DIR", raising=False)
    monkeypatch.delenv("NOTES_RETENTION_DAYS", raising=False)
    defaults = load_settings(env_path=tmp_path / "none.env")
    assert (defaults.notes_export_dir, defaults.notes_retention_days) == (None, 0)

    monkeypatch.setenv("NOTES_EXPORT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("NOTES_RETENTION_DAYS", "-1")
    with pytest.raises(ValueError, match="NOTES_RETENTION_DAYS"):
        load_settings(env_path=tmp_path / "none.env")


def _texts(jarvis: _Jarvis, kind: str = "note") -> list[str]:
    return [row["text"] for row in jarvis.repo.list_notes(kind)]


def test_deleting_reads_the_note_back_and_waits_for_a_yes(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "Visit the bank at 3 p.m.")
    jarvis.repo.add_note("note", "The locker is upstairs")
    question = "Delete this note, sir? Visit the bank at 3 p.m. Yes or no."
    assert jarvis.say("Delete the bank note") == question
    assert len(_texts(jarvis)) == 2
    assert jarvis.say("no") == "Cancelled, sir."
    assert len(_texts(jarvis)) == 2

    jarvis.say("Delete the bank note")
    assert jarvis.say("what") == f"Sorry, I didn't catch that. {question}"
    assert jarvis.say("yes").startswith("Deleted, sir.")
    assert _texts(jarvis) == ["The locker is upstairs"]
    deleted = jarvis.repo.list_recent_tool_calls(1)[0]
    assert (deleted["action"], deleted["risk"], deleted["confirmed"]) == ("delete", "destructive", 1)

    assert jarvis.say("undo that").startswith("Undone, sir.")
    assert _texts(jarvis) == ["Visit the bank at 3 p.m.", "The locker is upstairs"]
    assert jarvis.sent == []
    jarvis.say("what is the capital of France")
    assert "bank" not in str(jarvis.sent) + str(jarvis.repo.list_recent_interactions(50))


@pytest.mark.parametrize("heard_by", ["summarize my notes", "what are my notes"])
@pytest.mark.parametrize("yes", ["yes", "delete them"])
def test_those_notes_are_the_ones_just_mentioned(jarvis: _Jarvis, heard_by: str, yes: str) -> None:
    jarvis.repo.add_note("note", "bank at 3")
    jarvis.repo.add_note("note", "locker upstairs")
    jarvis.say(heard_by)
    question = jarvis.say("Remove those two notes from my list,")
    assert question == "Delete these 2 notes, sir? locker upstairs. bank at 3. Yes or no." or (
        question == "Delete these 2 notes, sir? bank at 3. locker upstairs. Yes or no."
    )
    jarvis.say(yes)
    assert _texts(jarvis) == []
    jarvis.say("bring them back")
    assert len(_texts(jarvis)) == 2


def test_a_wrong_count_or_nothing_mentioned_deletes_nothing(jarvis: _Jarvis) -> None:
    for text in ("one thing", "another thing", "a last thing"):
        jarvis.repo.add_note("note", text)
    assert "couldn't find" in jarvis.say("delete those two notes")
    jarvis.say("what are my notes")
    assert "couldn't find" in jarvis.say("delete those two notes")
    assert jarvis.router.confirmation_gate.get_active() is None


def test_delete_it_is_left_alone_when_no_note_was_mentioned(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "bank at 3")
    assert jarvis.router.route("delete it") is None
    assert jarvis.router.confirmation_gate.get_active() is None


@pytest.mark.parametrize(
    ("spoken", "deleted"),
    [
        ("delete note 1", ["Italian dinner"]),
        ("delete my last note", ["Italian dinner"]),
        ("delete the second note", ["Italian lunch"]),
        ("delete the last two notes", ["Italian dinner", "Italian lunch"]),
        ("remove the note about the bank", ["bank at 3"]),
        ("delete all my notes", ["Italian dinner", "Italian lunch", "bank at 3"]),
    ],
)
def test_ways_to_pick_what_to_delete(jarvis: _Jarvis, spoken: str, deleted: list[str]) -> None:
    before = ["bank at 3", "Italian lunch", "Italian dinner"]
    for text in before:
        jarvis.repo.add_note("note", text)
    jarvis.say(spoken)
    jarvis.say("yes")
    assert set(_texts(jarvis)) == set(before) - set(deleted)


def test_several_matches_ask_which_one_and_then_for_a_yes(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "Italian lunch")
    jarvis.repo.add_note("note", "Italian dinner")
    assert jarvis.say("delete the Italian note").endswith("Which one?")
    assert jarvis.say("the second one").startswith("Delete this note, sir? Italian lunch.")
    jarvis.say("yes")
    assert _texts(jarvis) == ["Italian dinner"]


def test_deleting_all_includes_finished_ones_and_leaves_todos(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "old")
    jarvis.repo.add_note("note", "new")
    jarvis.repo.add_note("todo", "buy milk")
    jarvis.repo.complete_note(1)
    assert "2 in total, including finished ones" in jarvis.say("delete all my notes")
    jarvis.say("yes")
    assert jarvis.repo.list_notes("note", include_done=True) == []
    assert _texts(jarvis, "todo") == ["buy milk"]
    assert jarvis.say("delete all my notes") == "You have no notes, sir."


@pytest.mark.parametrize(
    ("spoken", "becomes"),
    [
        ("change the bank note to 4 pm", "Visit the bank at 4 pm with ID"),
        ("change 3 pm to 4 pm in the bank note", "Visit the bank at 4 pm with ID"),
        ("change the bank note from 3 pm to 4 pm", "Visit the bank at 4 pm with ID"),
        ("change the time to 4 pm in the bank note", "Visit the bank at 4 pm with ID"),
        ("change the bank note to call the bank instead", "call the bank instead"),
        ("add bring cash to the bank note", "Visit the bank at 3 p.m. with ID, bring cash"),
    ],
)
def test_editing_says_the_new_text_and_can_be_undone(
    jarvis: _Jarvis, spoken: str, becomes: str
) -> None:
    original = "Visit the bank at 3 p.m. with ID"
    jarvis.repo.add_note("note", original)
    assert jarvis.say(spoken) == f"Changed, sir. It now says: {becomes}"
    assert _texts(jarvis) == [becomes]
    jarvis.say("undo that")
    assert _texts(jarvis) == [original]
    assert "no recent note change" in jarvis.say("undo that")


def test_editing_asks_for_what_is_missing(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", "bank at 3")
    assert jarvis.say("edit the bank note") == "What should it say, sir?"
    assert jarvis.say("Bank at 5.") == "Changed, sir. It now says: Bank at 5"
    assert "couldn't find those words" in jarvis.say("change Monday to Friday in the bank note")
    assert _texts(jarvis) == ["Bank at 5"]


def test_undo_covers_adding_and_marking_done_but_expires(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis.say("add buy milk to my to-do list")
    jarvis.say("mark buy milk done")
    jarvis.say("undo that")
    assert _texts(jarvis, "todo") == ["buy milk"]
    jarvis.say("add buy eggs to my to-do list")
    jarvis.say("undo that")
    assert _texts(jarvis, "todo") == ["buy milk"]
    jarvis.say("mark buy milk done")
    monkeypatch.setattr("backend.system_tools.notes.UNDO_SECONDS", -1)
    assert "no recent note change" in jarvis.say("undo that")


def test_the_model_cannot_change_or_delete_notes(jarvis: _Jarvis) -> None:
    jarvis.repo.add_note("note", SECRET)
    for op in ("edit", "append", "delete", "undo"):
        result = jarvis.executor.execute("write_note", {"operation": op, "text": "locker"})
        assert result["status"] == "error" and "Zebra" not in str(result)
    assert _texts(jarvis) == [SECRET]
