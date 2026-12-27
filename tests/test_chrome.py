"""Tests for opening Chrome in a chosen profile. Nothing is really started."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.audio.stt import build_vocabulary_hint
from backend.brain.tool_registry import ToolExecutor
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router import fast_path
from backend.router.chrome_commands import parse_chrome_command
from backend.router.fast_path import FastPathRouter
from backend.system_tools import chrome, chrome_setup
from backend.system_tools.contracts import ConfirmationGate, make_result

WORK, HOME = '"--profile-directory=Profile 1"', "--profile-directory=Default"


class _Jarvis:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = tmp_path
        self.chrome_folder = tmp_path / "Chrome"
        for name in ("Default", "Profile 1"):
            (self.chrome_folder / name).mkdir(parents=True)
        monkeypatch.setattr(chrome, "chrome_data_folder", lambda: self.chrome_folder)
        monkeypatch.setattr(chrome_setup, "chrome_data_folder", lambda: self.chrome_folder)
        monkeypatch.setattr(chrome, "resolve_executable", lambda _spec: "chrome.exe")
        self.launched: list[str] = []
        self.launch_error: OSError | None = None
        monkeypatch.setattr(chrome, "launch_win32_no_focus", self._launch)
        monkeypatch.setattr(
            fast_path, "manage_app", lambda op, app: make_result("ok", f"app_{op}", "Plain app.")
        )
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.repo.replace_chrome_profiles({"personal": "Default", "work": "Profile 1"})
        self.gate = ConfirmationGate()
        self.router = FastPathRouter(
            repository=self.repo, confirmation_gate=self.gate, web_daily_cap=5
        )
        self.remembered: list[str] = []
        self.spoken = ""

    def _launch(self, _executable: str, arguments: str, **_kw: Any) -> int:
        if self.launch_error:
            raise self.launch_error
        self.launched.append(arguments)
        return 1

    def record_exchange(self, transcript: str, _reply: str) -> None:
        self.remembered.append(transcript)

    def generate_reply(self, transcript: str, **options: Any) -> Any:
        kind = "web" if options.get("use_web") else "model"
        return SimpleNamespace(
            text=f"{kind}: {transcript}", final_status="ok", latency_ms=0.0, cost_inr=0.0,
            tool_names=(), error_message=None, input_tokens=0, output_tokens=0, thought_tokens=0,
        )

    def speak(self, text: str, **_kw: Any) -> Any:
        self.spoken = text
        return SimpleNamespace(
            first_audio_ms=0.0, cost_inr=0.0, chars_used=0, free_tier_remaining=0, interrupted=False
        )

    def say(self, transcript: str) -> str:
        process_transcript(
            transcript=transcript, stt_ms=0.0, wake_label="test", repo=self.repo,
            brain=self, tts=SimpleNamespace(free_tier_limit=1, speak=self.speak),  # type: ignore[arg-type]
            fast_path=self.router,
        )
        return self.spoken


@pytest.fixture
def jarvis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Jarvis:
    return _Jarvis(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("spoken", "arguments", "reply"),
    [
        ("Open Chrome in my work profile", WORK, "Opening Chrome in your work profile, sir."),
        ("Open my work profile", WORK, "Opening Chrome in your work profile, sir."),
        ("Open YouTube", "https://www.youtube.com/", "Opening YouTube, sir."),
        (
            "Open Gmail in Chrome in my personal profile.",
            f"{HOME} https://mail.google.com/",
            "Opening Gmail in your personal profile, sir.",
        ),
        ("Open git hub with work", f"{WORK} https://github.com/", "Opening GitHub in your work profile, sir."),
        ("Open a new tab in my word profile", f"{WORK} {chrome.NEW_TAB_URL}",
         "Opening a new tab in your work profile, sir."),
        (
            "Hey Jarvis, can you search for C++ jobs in Chrome in my work profile?",
            f"{WORK} https://www.google.com/search?q=C%2B%2B+jobs",
            "Opening your Google search in your work profile, sir.",
        ),
        ("Search Chrome for salt and pepper", "https://www.google.com/search?q=salt+and+pepper",
         "Opening your Google search, sir."),
        ("Search the web for cats in Chrome", "https://www.google.com/search?q=cats",
         "Opening your Google search, sir."),
        ("Look up cats on YouTube", "https://www.youtube.com/results?search_query=cats",
         "Opening your YouTube search, sir."),
        ("Search YouTube for cats in Chrome", "https://www.youtube.com/results?search_query=cats",
         "Opening your YouTube search, sir."),
        ("Search Chrome for how to open a bank account",
         "https://www.google.com/search?q=how+to+open+a+bank+account",
         "Opening your Google search, sir."),
        ("Open the work Chrome profile", WORK, "Opening Chrome in your work profile, sir."),
        ("Open youtube.com", "https://www.youtube.com/", "Opening YouTube, sir."),
        ("Search YouTube for lofi beats", "https://www.youtube.com/results?search_query=lofi+beats",
         "Opening your YouTube search, sir."),
    ],
)
def test_opening_things(jarvis: _Jarvis, spoken: str, arguments: str, reply: str) -> None:
    assert jarvis.say(spoken) == reply
    assert jarvis.launched == [arguments]


def test_the_default_profile_is_used_everywhere(jarvis: _Jarvis) -> None:
    assert jarvis.say("Open Chrome") == "Plain app."
    assert jarvis.say("Use my work profile by default").startswith("I'll use your work profile")
    assert jarvis.say("What's my default profile?") == (
        "Your profiles are personal and work, sir. I use work unless you name another."
    )
    jarvis.say("Open Chrome")
    jarvis.say("Open YouTube")
    ToolExecutor(repository=jarvis.repo, confirmation_gate=jarvis.gate).execute(
        "manage_app", {"operation": "open", "app_name": "chrome"}
    )
    assert jarvis.launched == [WORK, f"{WORK} https://www.youtube.com/", WORK]
    jarvis.say("Forget my default profile")
    assert jarvis.say("Open Chrome") == "Plain app."


def test_an_unclear_profile_opens_nothing(jarvis: _Jarvis) -> None:
    asked = "I don't know that profile, sir. I know personal and work."
    assert jarvis.say("Open YouTube in my school profile") == asked
    assert jarvis.say("Use my word profile by default") == asked  # Close, but this is saved
    assert jarvis.repo.get_preference(chrome.DEFAULT_PROFILE) is None
    assert "incognito" in jarvis.say("Open Chrome in incognito mode")
    assert jarvis.say("Open banana.com in Chrome").startswith("That site isn't on my list")
    assert jarvis.say("Close my work profile").startswith("I can only close all of Chrome")
    jarvis.repo.replace_chrome_profiles({})
    assert "setup command" in jarvis.say("Open Chrome in my work profile")
    assert jarvis.launched == [] and jarvis.gate.get_active() is None


@pytest.mark.parametrize("folder", ["Profile 9", "..", "Profile 1 --load-extension=x", ""])
def test_a_missing_or_odd_folder_is_never_passed_to_chrome(jarvis: _Jarvis, folder: str) -> None:
    jarvis.repo.replace_chrome_profiles({"work": folder})
    assert jarvis.say("Open my work profile").startswith("I can't find your work profile")
    assert jarvis.launched == []


def test_chrome_missing_or_failing_is_explained(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch
) -> None:
    jarvis.launch_error = OSError("https://secret")
    assert jarvis.say("Search Chrome for a surprise party") == "Chrome wouldn't start, sir."
    monkeypatch.setattr(chrome, "resolve_executable", lambda _spec: None)
    assert jarvis.say("Open YouTube") == "I couldn't find Chrome on this PC, sir."


def test_search_words_cannot_change_the_address() -> None:
    url = chrome.search_url('" --load-extension=C:\\x & %TEMP% #?q=नमस्ते')
    assert url.startswith("https://www.google.com/search?q=%22+--load-extension%3D")
    assert not set(url) & set('" \\<>|') and url.count("&") == 0 and url.count("?") == 1
    assert len(chrome.search_url("a" * 5000)) < 400


def test_search_words_stay_out_of_the_history(jarvis: _Jarvis) -> None:
    jarvis.say("Search Chrome for a surprise party")
    assert jarvis.repo.list_recent_interactions(limit=1)[0]["raw_transcript"] == "[chrome search]"
    assert jarvis.remembered == []
    assert all(b"surprise" not in f.read_bytes() for f in jarvis.folder.rglob("*") if f.is_file())


@pytest.mark.parametrize(
    "spoken",
    [
        "Search the web for pasta recipes", "Search my notes", "Open Chrome", "Close Chrome",
        "Open the garage", "Take me to church", "Start the timer", "Open the jarvis workspace",
        "Google how to withdraw money from a bank account", "Search the web for a break from work",
        "Search the web for problems with Chrome", "Search my notes from work",
        "Look at this video on YouTube", "Open the C drive", "Open one drive",
        "What is my current account?", "Search Chrome for cats and set the volume to 30",
        "Set volume to 30", "Use a different account", "What's on my screen?", "Open VS Code",
    ],
)
def test_other_commands_are_left_alone(spoken: str) -> None:
    assert parse_chrome_command(spoken, ["work", "personal"]) is None


def test_two_commands_at_once_are_not_guessed_at(jarvis: _Jarvis) -> None:
    assert jarvis.say("Open YouTube and set the volume to 30").startswith("model:")
    assert jarvis.launched == []


@pytest.mark.parametrize("spoken", ["Open YouTube", "New tab", "Search Chrome for cats"])
def test_a_chrome_command_drops_an_open_question(jarvis: _Jarvis, spoken: str) -> None:
    assert jarvis.say("Close Chrome") == "Close Chrome? Yes or no."
    assert jarvis.say(spoken).startswith("Opening")
    assert jarvis.gate.get_active() is None  # A later "yes" must not close Chrome
    assert "cats" not in str(jarvis.remembered)


def test_nicknames_with_an_apostrophe_or_a_number(jarvis: _Jarvis) -> None:
    jarvis.repo.replace_chrome_profiles({"mums": "Default", "work 2": "Profile 1"})
    jarvis.say("Open YouTube in my mum's profile")
    jarvis.say("Open Chrome with mum\u2019s")
    assert jarvis.say("Open my work three profile").startswith("I don't know that profile")
    assert jarvis.launched == [f"{HOME} https://www.youtube.com/", HOME]


def test_every_site_is_a_plain_https_address() -> None:
    assert all(url.startswith("https://") and " " not in url for url, _names in chrome.SITES.values())
    names = [n.lower().replace(" ", "") for name, (_u, more) in chrome.SITES.items() for n in (name, *more)]
    assert len(names) == len(set(names))


def test_setup_saves_nicknames_but_no_email(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    people = {
        "Profile 2": {"name": "someone@example.com", "user_name": "someone@example.com"},
        "Default": {"name": "Alex", "gaia_name": "Alex Example", "user_name": "alex@example.com"},
        "Guest Profile": {"name": "Guest"},
    }
    state = {"profile": {"info_cache": people}}
    (jarvis.chrome_folder / "Local State").write_text(json.dumps(state), encoding="utf-8")
    answers = iter(["my profile", "My Main", "main", "???", "School", "nobody", "school"])
    monkeypatch.setattr("builtins.input", lambda prompt="": print(prompt) or next(answers))
    assert chrome_setup.set_up_chrome_profiles(jarvis.repo) == 0
    assert jarvis.repo.list_chrome_profiles() == {"main": "Default", "school": "Profile 2"}
    assert chrome.default_profile(jarvis.repo) == "school"
    shown = capsys.readouterr().out
    assert "Alex / Alex Example" in shown and "@" not in shown and "Guest" not in shown
    assert "my main profile" in build_vocabulary_hint((), jarvis.repo.list_chrome_profiles())


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_setup_can_be_stopped_halfway(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch, stop: type[BaseException]
) -> None:
    before = jarvis.repo.list_chrome_profiles()
    state = {"profile": {"info_cache": {"Default": {"name": "Alex"}}}}
    (jarvis.chrome_folder / "Local State").write_text(json.dumps(state), encoding="utf-8")

    def _stop(_prompt: str = "") -> str:
        raise stop

    monkeypatch.setattr("builtins.input", _stop)
    assert chrome_setup.set_up_chrome_profiles(jarvis.repo) == 1
    assert jarvis.repo.list_chrome_profiles() == before


def test_setup_changes_nothing_when_skipped_or_unreadable(
    jarvis: _Jarvis, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = jarvis.repo.list_chrome_profiles()
    assert chrome_setup.set_up_chrome_profiles(jarvis.repo) == 1  # No list to read
    state = {"profile": {"info_cache": {"Default": {"name": "Alex"}}}}
    (jarvis.chrome_folder / "Local State").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    assert chrome_setup.set_up_chrome_profiles(jarvis.repo) == 0
    assert jarvis.repo.list_chrome_profiles() == before
