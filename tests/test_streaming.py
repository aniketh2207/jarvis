"""Tests for speaking a reply while it is still being written, and for reply times."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from backend.audio.tts import ChirpTTS
from backend.brain.circuit_breaker import DailyCapExceededError, DailyCircuitBreaker
from backend.brain.private_context import PrivateContext
from backend.brain.streaming import SentenceSplitter, StreamedReply
from backend.brain.tool_registry import ToolExecutor
from backend.brain.vertex_client import VertexBrainClient
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router.fast_path import FastPathRouter
from backend.system_tools.contracts import ConfirmationGate


@pytest.fixture
def repo(tmp_path: Path) -> JarvisRepository:
    return JarvisRepository(tmp_path / "jarvis.db")


@pytest.mark.parametrize(
    ("pieces", "sentences"),
    [
        (["Hello, s", "ir. All is", " well. Good"], ["Hello, sir.", "All is well.", "Good"]),
        (["It is 1.5 degrees! Brr."], ["It is 1.5 degrees!", "Brr."]),
        (["Mr. Stark and J. Smith, e.g. them, sir."], ["Mr. Stark and J. Smith, e.g. them, sir."]),
        (['He said "no." ', "Then left?"], ['He said "no."', "Then left?"]),
        (["", "  "], []),
    ],
)
def test_sentences_are_split_as_they_arrive(pieces: list[str], sentences: list[str]) -> None:
    splitter = SentenceSplitter()
    found = [sentence for piece in pieces for sentence in splitter.feed(piece)]
    assert found + splitter.flush() == sentences


def _brain(repo: JarvisRepository, stream: Any, *, cap: int = 20) -> VertexBrainClient:
    return VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=cap),
        tool_executor=ToolExecutor(repository=repo, confirmation_gate=ConfirmationGate()),
        client=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)),
        timeout_s=2.0,
    )


def _piece(text: str, tokens: int = 0) -> Any:
    usage = SimpleNamespace(prompt_token_count=100, candidates_token_count=tokens)
    return SimpleNamespace(text=text, usage_metadata=usage if tokens else None)


class _Turn:
    """One "summarize my notes" turn with a fake model stream and a fake voice."""

    def __init__(self, repo: JarvisRepository, brain: Any, *, interrupt_after: int = 99) -> None:
        self.spoken: list[str] = []
        self.first_spoken = threading.Event()
        repo.add_note("note", "a made-up note")

        def speak(text: Any, **_kw: Any) -> Any:
            for sentence in [text] if isinstance(text, str) else text:
                self.spoken.append(sentence)
                self.first_spoken.set()
                if len(self.spoken) >= interrupt_after:
                    break
            return SimpleNamespace(
                chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0,
                interrupted=len(self.spoken) >= interrupt_after,
            )

        self.run = lambda: process_transcript(
            transcript="summarize my notes", stt_ms=0.0, wake_label="test", repo=repo, brain=brain,
            tts=SimpleNamespace(free_tier_limit=1, speak=speak),  # type: ignore[arg-type]
            fast_path=FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate()),
        )


def test_speech_starts_before_the_reply_is_finished(repo: JarvisRepository) -> None:
    def stream(**_kw: Any) -> Iterator[Any]:
        yield _piece("First, sir. Sec")
        assert turn.first_spoken.wait(2.0), "Nothing was spoken until the reply was complete"
        yield _piece("ond, sir.", tokens=10)

    turn = _Turn(repo, _brain(repo, stream))
    assert turn.run() is False
    assert turn.spoken == ["First, sir.", "Second, sir."]
    row = repo.list_recent_interactions(limit=1)[0]
    assert row["status"] == "ok"
    costs = repo.list_recent_costs(limit=5)
    assert [(c["input_tokens"], c["output_tokens"]) for c in costs] == [(100, 10)]


def test_interrupting_a_streamed_reply_still_logs_its_cost(repo: JarvisRepository) -> None:
    turn = _Turn(
        repo,
        _brain(repo, lambda **_kw: iter([_piece("One. Two. "), _piece("Three.", tokens=7)])),
        interrupt_after=1,
    )
    assert turn.run() is True
    assert turn.spoken == ["One."]
    assert repo.list_recent_costs(limit=1)[0]["output_tokens"] == 7


@pytest.mark.parametrize("pieces_before", [0, 1])
def test_a_failed_stream_is_reported(repo: JarvisRepository, pieces_before: int) -> None:
    def stream(**_kw: Any) -> Iterator[Any]:
        yield from [_piece("One. Tw")] * pieces_before
        raise RuntimeError("cut off")

    turn = _Turn(repo, _brain(repo, stream))
    turn.run()
    assert turn.spoken[-1] == "I encountered an error processing that request."
    row = repo.list_recent_interactions(limit=1)[0]
    assert row["status"] == "error" and "cut off" in row["error_message"]


def test_the_daily_cap_still_applies(repo: JarvisRepository) -> None:
    brain = _brain(repo, lambda **_kw: pytest.fail("The model was called"), cap=0)
    reply = StreamedReply(
        lambda put: brain.generate_reply("hi", private_context=PrivateContext("notes", "x"), on_sentence=put), timeout_s=2.0
    )
    assert reply.wait_for_first() is False
    with pytest.raises(DailyCapExceededError):
        reply.result()


def test_a_silent_stream_times_out() -> None:
    release = threading.Event()
    reply = StreamedReply(lambda _put: release.wait(5.0), timeout_s=0.05)
    with pytest.raises(TimeoutError):
        reply.wait_for_first()
    release.set()


def test_a_request_that_may_use_tools_is_never_spoken_early(repo: JarvisRepository) -> None:
    """Early words could claim an action that then fails or needs a yes."""
    brain = _brain(repo, lambda **_kw: pytest.fail("Streamed while tools were available"))
    brain._client.models.generate_content = lambda **_kw: SimpleNamespace(
        text="Done, sir.", function_calls=[], candidates=[], usage_metadata=None
    )
    early: list[str] = []
    assert brain.generate_reply("close chrome", on_sentence=early.append).text == "Done, sir."
    assert early == []


def _voice(repo: JarvisRepository, monkeypatch: pytest.MonkeyPatch, synthesize: Any) -> ChirpTTS:
    engine = ChirpTTS.__new__(ChirpTTS)
    engine.repository = repo
    engine.voice_name = "en-GB-Chirp3-HD-Charon"
    engine.language_code = "en-GB"
    engine.fx_rate_inr = 92.39
    engine.free_tier_limit = 1_000_000
    engine.timeout_s = 2.0

    class _Output:
        def __init__(self, **_kw: Any) -> None: ...
        def __enter__(self) -> _Output:
            return self
        def __exit__(self, *_a: Any) -> None: ...
        def write(self, _data: bytes) -> None: ...

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawOutputStream=_Output))
    engine._client = SimpleNamespace(streaming_synthesize=synthesize)  # type: ignore[assignment]
    return engine


def test_sentences_share_one_speech_request(
    repo: JarvisRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []

    def synthesize(requests: Any, timeout: float) -> Iterator[Any]:
        assert timeout > 2.0  # The reply may still be being written
        for request in requests:
            if request.input.text:
                said.append(request.input.text)
                yield SimpleNamespace(audio_content=b"\x01\x00" * 100)

    result = _voice(repo, monkeypatch, synthesize).speak(iter(["One.", "Two."]))
    assert said == ["One. ", "Two. "]
    assert result.chars_used == 8 and repo.get_monthly_tts_chars() == 8


def test_all_sentences_are_spoken_when_speech_streaming_fails(
    repo: JarvisRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    def synthesize(requests: Any, timeout: float) -> Any:
        incoming = iter(requests)
        next(incoming), next(incoming)  # Settings and the first sentence, then the line drops
        raise RuntimeError("unavailable")

    voice = _voice(repo, monkeypatch, synthesize)
    fallback: list[str] = []
    monkeypatch.setattr(
        voice, "_play_unary_fallback", lambda text, _t0, **_kw: fallback.append(text) or 1.0
    )
    voice.speak(iter(["One.", "Two."]))
    assert fallback == ["One. Two."]


def test_reply_times(repo: JarvisRepository) -> None:
    assert repo.get_reply_times()["local"] == {"count": 0, "p50_ms": None, "p95_ms": None}
    for number in range(1, 101):
        repo.log_interaction(
            raw_transcript="x", route="vertex_ai", status="ok", latency_ms=number * 10.0
        )
    repo.log_interaction(raw_transcript="x", route="vertex_ai", status="error", latency_ms=99_999.0)
    repo.log_interaction(
        raw_transcript="[timer]", route="local_fast_path", status="ok", latency_ms=99_999.0
    )
    times = repo.get_reply_times()
    assert times["model"] == {"count": 100, "p50_ms": 500, "p95_ms": 950}
    assert times["local"]["count"] == 0


def test_the_connection_is_opened_early_but_not_repeatedly(repo: JarvisRepository) -> None:
    brain = _brain(repo, None)
    asked: list[str] = []
    opened = threading.Event()
    brain._client.models.get = lambda model: (asked.append(model), opened.set())
    brain.connect_early()
    assert opened.wait(2.0)
    with brain._connecting:  # Wait for the background thread to finish
        pass
    brain.connect_early()
    assert asked == [brain.model]


def test_an_early_connection_failure_is_harmless(repo: JarvisRepository) -> None:
    brain = _brain(repo, None)
    failed = threading.Event()

    def _offline(model: str) -> None:
        failed.set()
        raise OSError("offline")

    brain._client.models.get = _offline
    brain.connect_early()
    assert failed.wait(2.0)
    with brain._connecting:
        pass
    assert brain._last_contact is None
