"""Tests for answers from the web: when they are used, what is said, counted and charged."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.brain import vertex_client
from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.tool_registry import ToolExecutor
from backend.brain.vertex_client import NO_WEB_SOURCE, VertexBrainClient
from backend.config import load_settings
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router.fast_path import FastPathRouter
from backend.router.location_commands import parse_location_command
from backend.router.normalizer import normalize_transcript
from backend.router.web_questions import needs_web
from backend.system_tools.contracts import ConfirmationGate


@pytest.mark.parametrize(
    "spoken",
    [
        "What's the weather in Mumbai?",
        "Will it rain tomorrow?",
        "What's the latest news?",
        "Who won the match yesterday?",
        "What is the current gold price?",
        "Search the web for good pasta recipes",
        "Can you look up the Eiffel Tower",
        "What's the latest version of Python?",
        "When is the next Avatar movie coming out? Check online.",
        "Dollar to rupee exchange rate",
        "What is the opening collection of doomsday?",
        "What's the weather in my city?",
        "Do I need an umbrella today?",
        "What's the chance of rain tonight?",
        "So how cold is it in Delhi right now?",
    ],
)
def test_questions_that_need_the_web(spoken: str) -> None:
    assert needs_web(normalize_transcript(spoken))


@pytest.mark.parametrize(
    "spoken",
    [
        "What's the capital of France?",
        "Tell me a joke",
        "What time is it?",
        "What is my battery level?",
        "Open Google Chrome",
        "Search my notes",
        "Google Chrome is slow",
        "What's on my screen?",
        "What's the weather in Mumbai and open Chrome",
        "Remind me about the news in 10 minutes",
        "Summarize the latest price list on my clipboard",
        "and tomorrow?",
    ],
)
def test_other_questions_do_not_use_the_web(spoken: str) -> None:
    assert not needs_web(normalize_transcript(spoken))


class _Jarvis:
    def __init__(self, tmp_path: Path, *, cap: int | None = 20) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.requests: list[Any] = []
        self.sources: tuple[str, ...] = ("bbc.com", "bbc.com", "imd.gov.in")
        self.answer = "It is raining, sir. "
        self.searches = ["weather mumbai", "mumbai rain"]
        gate = ConfirmationGate()
        self.router = FastPathRouter(repository=self.repo, confirmation_gate=gate, web_daily_cap=cap)
        self.brain = VertexBrainClient(
            repository=self.repo,
            circuit_breaker=DailyCircuitBreaker(self.repo, daily_cap=50),
            tool_executor=ToolExecutor(repository=self.repo, confirmation_gate=gate),
            client=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=lambda **request: (
                        self._from_the_web(request) if _used_web(request) else self._plain(request)
                    )
                )
            ),
        )
        self.spoken: list[str] = []

    def _plain(self, request: Any) -> Any:
        self.requests.append(request)
        return SimpleNamespace(
            text="Paris, sir.", function_calls=[], candidates=[], usage_metadata=None
        )

    def _from_the_web(self, request: Any) -> Any:
        self.requests.append(request)
        grounding = SimpleNamespace(
            web_search_queries=self.searches,
            grounding_chunks=[
                SimpleNamespace(web=SimpleNamespace(domain=None, title=name)) for name in self.sources
            ],
        )
        return SimpleNamespace(
            text=self.answer,
            usage_metadata=None,
            function_calls=[],
            candidates=[SimpleNamespace(grounding_metadata=grounding)],
        )

    def say(self, transcript: str) -> str:
        def speak(text: Any, **_kw: Any) -> Any:
            self.spoken.append(text if isinstance(text, str) else " ".join(text))
            return SimpleNamespace(
                chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0
            )

        process_transcript(
            transcript=transcript, stt_ms=0.0, wake_label="test", repo=self.repo, brain=self.brain,
            tts=SimpleNamespace(free_tier_limit=1, speak=speak),  # type: ignore[arg-type]
            fast_path=self.router,
        )
        return self.spoken[-1]


def _used_web(request: Any) -> bool:
    return request["config"].tools[0].google_search is not None


def test_a_web_answer_names_its_sources_and_is_counted(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    assert jarvis.say("What's the weather in Mumbai?") == (
        "It is raining, sir. That is from the web, according to bbc.com and imd.gov.in."
    )
    assert _used_web(jarvis.requests[0])
    assert jarvis.requests[0]["config"].tools[0].function_declarations is None
    assert jarvis.repo.count_web_requests_today() == 1
    assert jarvis.repo.count_web_searches_this_month() == 2
    assert jarvis.repo.list_recent_interactions(limit=1)[0]["tool_name"] == "web_search"
    assert jarvis.repo.list_recent_tool_calls(limit=1)[0]["tool"] == "web"

    assert jarvis.say("What's the capital of France?") == "Paris, sir."
    assert not _used_web(jarvis.requests[1])
    assert jarvis.repo.count_web_requests_today() == 1


def test_a_short_reply_continues_a_web_answer(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    jarvis.say("What's the weather in Pune?")
    jarvis.say("Mumbai")
    jarvis.say("and what about tomorrow?")
    assert [_used_web(request) for request in jarvis.requests] == [True, True, True]
    jarvis.say("What's the capital of France?")
    jarvis.say("and Spain?")  # No longer about the web answer
    assert not _used_web(jarvis.requests[-1])


def test_jarvis_asks_for_a_place_instead_of_letting_the_search_guess(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    assert jarvis.say("Hey Jarvis, what is the weather?").startswith("Which place, sir?")
    assert jarvis.requests == []
    jarvis.say("Hyderabad, India.")
    assert _used_web(jarvis.requests[0])
    assert "what is the weather" in str(jarvis.requests[0]["contents"])


def test_a_saved_location_is_used_only_when_no_place_is_named(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    assert "Hyderabad, India" in jarvis.say("Hey Jarvis, update my location to Hyderabad, India.")
    for spoken, sent in [
        ("What's the weather?", True),
        ("Will it rain tomorrow?", True),
        ("Petrol price near me", True),
        ("So, what is the weather currently?", True),
        ("I want you to give the weather to my location.", True),
        ("What's the weather like where I live?", True),
        ("Can you tell me if it's going to rain today?", True),
        ("So, what's the weather in Delhi?", False),
        ("What's the weather in Mumbai?", False),
        ("What's the latest news?", False),
    ]:
        jarvis.brain.memory.clear()
        jarvis.say(spoken)
        assert _used_web(jarvis.requests[-1])
        assert ("Hyderabad" in str(jarvis.requests[-1]["contents"])) is sent, spoken
    assert jarvis.say("What's my location?") == "Your saved location is Hyderabad, India, sir."
    jarvis.say("Forget my location")
    assert jarvis.say("What's the weather?").startswith("Which place, sir?")


@pytest.mark.parametrize(
    "spoken", ["My location is wrong", "My location is off", "Is my location private?"]
)
def test_remarks_about_a_location_do_not_replace_it(spoken: str) -> None:
    assert parse_location_command(spoken) is None


def test_page_titles_are_not_read_out_and_the_note_is_not_remembered(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    jarvis.sources = ("Current time information in London, GB.",)
    assert jarvis.say("What's the weather in London?").endswith("sir. That is from the web.")
    assert jarvis.brain.memory.get_turns()[-1][1] == "It is raining, sir."


def test_a_question_back_needs_no_source(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    jarvis.sources, jarvis.answer = (), "Which place, sir?"
    assert jarvis.say("What is the current petrol price?") == "Which place, sir?"


def test_an_answer_the_model_did_not_look_up_is_not_spoken(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path)
    jarvis.sources = ()
    assert jarvis.say("What's the latest news?") == NO_WEB_SOURCE
    assert "raining" not in str(jarvis.brain.memory.get_turns())
    assert len(jarvis.requests) == 2  # Asked once more, counted as one question
    assert jarvis.repo.count_web_requests_today() == 1
    assert jarvis.repo.count_web_searches_this_month() == 0


def test_the_daily_limit_is_separate_and_explained(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path, cap=1)
    jarvis.say("What's the latest news?")
    assert jarvis.say("What's the weather in Mumbai?") == (
        "That needs the web, sir, and today's limit of 1 is used up."
    )
    assert len(jarvis.requests) == 1
    assert jarvis.say("What's the capital of France?") == "Paris, sir."


def test_searches_cost_money_only_after_the_free_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vertex_client, "WEB_SEARCHES_FREE_PER_MONTH", 3)
    jarvis = _Jarvis(tmp_path)
    for expected_searches_billed in (0, 1, 2):
        jarvis.say("What's the latest news?")
        cost = jarvis.repo.list_recent_costs(limit=1)[0]["cost_usd"]
        assert cost == pytest.approx(expected_searches_billed * 0.014)


def test_on_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_ANSWERS", raising=False)
    assert load_settings(env_path=tmp_path / "none.env").web_answers is True


def test_no_web_search_when_switched_off(tmp_path: Path) -> None:
    jarvis = _Jarvis(tmp_path, cap=None)
    jarvis.say("What's the weather in Mumbai?")
    assert not _used_web(jarvis.requests[0])


def test_an_older_database_is_updated_and_keeps_its_costs(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    repo = JarvisRepository(path)
    repo.log_cost(service="vertex_ai", model_or_voice="m", cost_inr=1.5)
    with sqlite3.connect(path) as conn:
        for column in ("web_request", "web_searches"):
            conn.execute(f"ALTER TABLE cost_ledger DROP COLUMN {column}")
    conn.close()
    repo = JarvisRepository(path)
    assert repo.count_web_requests_today() == 0
    assert repo.get_monthly_summary()["total_cost_inr"] == 1.5
