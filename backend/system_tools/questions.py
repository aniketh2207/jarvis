"""Questions a local command asks when it needs more detail, such as "Which one, sir?"."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from backend.system_tools.contracts import make_result

QuestionKind = Literal["which_timer", "timer_length", "note_text", "which_todo", "watch_for"]


@dataclass(frozen=True)
class Choice:
    """One thing the user can pick, in the order it was spoken."""

    id: int
    text: str
    number: int  # The number the user would say for it
    duration_s: int | None = None


@dataclass(frozen=True)
class Question:
    kind: QuestionKind
    command: Any  # The TimerCommand, NoteCommand or WatchCommand to finish once answered
    choices: tuple[Choice, ...] = ()


def ask(action: str, message: str, question: Question) -> dict[str, Any]:
    """Return a question. It is not a failure, so its status is "ok"."""
    return make_result("ok", action, message, {"question": question})


def take_question(result: dict[str, Any]) -> Question | None:
    """Remove and return the question in a result, so it is never sent or stored."""
    return result["data"].pop("question", None)
