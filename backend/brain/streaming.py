"""Turns a reply that is still being written into sentences that can be spoken straight away."""

from __future__ import annotations

import queue
import re
import threading
from collections.abc import Callable, Iterator
from typing import Any

# A sentence end followed by a space, but not after "Mr." or an initial such as "J."
_SENTENCE_END = re.compile(
    r"(?<!\bMr)(?<!\bMs)(?<!\bDr)(?<!\bSt)(?<!\bvs)(?<!\bMrs)(?<!\betc)(?<!\be\.g)(?<!\bi\.e)"
    r"(?<!\b[A-Z])[.!?]+[\"')\]]*\s+"
)
_DONE = object()


class SentenceSplitter:
    """Collects pieces of text and gives back each sentence once it is complete."""

    def __init__(self) -> None:
        self._text = ""

    def feed(self, piece: str) -> list[str]:
        self._text += piece
        sentences: list[str] = []
        while match := _SENTENCE_END.search(self._text):
            sentences.append(self._text[: match.end()].strip())
            self._text = self._text[match.end() :]
        return [sentence for sentence in sentences if sentence]

    def flush(self) -> list[str]:
        """Return what is left when the reply is finished."""
        rest, self._text = self._text.strip(), ""
        return [rest] if rest else []


class StreamedReply:
    """Runs `generate` in the background and hands over its sentences as they arrive.

    `generate` receives a function to call with each sentence, and returns the whole reply.
    """

    def __init__(self, generate: Callable[[Callable[[str], None]], Any], *, timeout_s: float) -> None:
        self._sentences: queue.Queue[Any] = queue.Queue()
        self._timeout_s = timeout_s
        self._error: BaseException | None = None
        self._result: Any = None
        self._first: str | None = None

        def _work() -> None:
            try:
                self._result = generate(self._sentences.put)
            except BaseException as exc:  # Raised again in the voice loop by result()
                self._error = exc
            finally:
                self._sentences.put(_DONE)

        self._thread = threading.Thread(target=_work, name="jarvis-reply", daemon=True)
        self._thread.start()

    def _next(self) -> str | None:
        try:
            item = self._sentences.get(timeout=self._timeout_s)
        except queue.Empty:
            raise TimeoutError(f"The reply stopped arriving for {self._timeout_s:.0f}s.") from None
        return None if item is _DONE else item

    def wait_for_first(self) -> bool:
        """Wait for something to say. False means the reply ended or failed without a sentence."""
        self._first = self._next()
        return self._first is not None

    def sentences(self) -> Iterator[str]:
        sentence = self._first
        while sentence is not None:
            yield sentence
            sentence = self._next()

    def result(self) -> Any:
        """Return the whole reply, or raise what went wrong while it was being written."""
        self._thread.join(timeout=self._timeout_s)
        if self._thread.is_alive():
            raise TimeoutError(f"The reply was not finished within {self._timeout_s:.0f}s.")
        if self._error is not None:
            raise self._error
        return self._result
