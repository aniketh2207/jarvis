"""Tests for clipboard requests: reading, sending to the model, rewriting and refusing secrets."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.vertex_client import VertexBrainClient
from backend.daemon import HudEventBroadcaster
from backend.db.repository import JarvisRepository
from backend.main import process_transcript
from backend.router import fast_path
from backend.router.clipboard_commands import parse_clipboard_command
from backend.router.fast_path import CLIPBOARD_REWRITE_CHARS, CLIPBOARD_SENT_CHARS, FastPathRouter
from backend.router.normalizer import normalize_transcript
from backend.system_tools.clipboard import PrivateClipboardError, looks_secret
from backend.system_tools.contracts import ConfirmationGate

# Made-up values, joined here so that secret scanners do not mistake this file for a leak
FAKE_SECRETS = [
    "Tr0ub4dor&3x",
    "ghp" + "_" + "a1B2" * 9,
    "AKIA" + "ABCDEFGHIJKLMNOP",
    "-----BEGIN RSA " + "PRIVATE KEY-----\nabc",
    "user: sam\npassword: hunter2",
    "the wifi password is blue-Horse-42",
    "api_key" + ' = "9f8e7d6c5b4a"',
    "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
    "Pay with 4111 1111 1111 1111 please",
    "use " + "xK9mQ2vL8pR4tY6wZ1nB" + " to sign in",
]


@pytest.mark.parametrize("text", FAKE_SECRETS)
def test_secrets_are_recognised(text: str) -> None:
    assert looks_secret(text)


@pytest.mark.parametrize(
    "text",
    [
        "Hey, can you send the report by 5 pm?",
        "I forgot my password again, sorry.",
        "The secret is out!",
        "https://example.com/Path/To/Page123?ref=Abc123",
        r"C:\Users\Sam\Documents\Report 2026.docx",
        "sam.lee42@example.com",
        "Order number 1234 5678 9012 3456 shipped",
        "Call +91 98765 43210",
        "antidisestablishmentarianism",
        "hello",
    ],
)
def test_ordinary_text_is_not_refused(text: str) -> None:
    assert not looks_secret(text)


@pytest.mark.parametrize(
    ("spoken", "action"),
    [
        ("Read my clipboard", "read"),
        ("What's on my clip board?", "read"),
        ("Summarize my clipboard.", "summarize"),
        ("Can you explain what's on my clipboard", "summarize"),
        ("Rewrite my clipboard more formally", "rewrite"),
        ("Make my clipboard shorter and more polite", "rewrite"),
        ("Fix the grammar in my clipboard", "rewrite"),
        ("Translate my clipboard to Hindi", "rewrite"),
        ("Restore my clipboard", "restore"),
        ("Put my clipboard back", "restore"),
        ("What is a clipboard?", None),
        ("Clear my clipboard", None),
        ("Read my last note", None),
    ],
)
def test_parse_clipboard_command(spoken: str, action: str | None) -> None:
    assert parse_clipboard_command(normalize_transcript(spoken)) == action


class _Jarvis:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = JarvisRepository(tmp_path / "jarvis.db")
        self.clipboard: str | Exception = "hey send me the file asap"
        self.answer: str | None = "Kindly send me the file at your earliest convenience."
        self.finish_reason: Any = types.FinishReason.STOP
        self.while_thinking: Any = lambda: None
        self.requests: list[Any] = []
        self.shown: list[str] = []
        self.spoken: list[str] = []
        self.hud = HudEventBroadcaster()
        monkeypatch.setattr(
            self.hud,
            "_dispatch",
            lambda e: self.shown.append(e["what"]) if e["type"] == "private_use" else None,
        )
        monkeypatch.setattr(fast_path, "read_clipboard", self._read)
        monkeypatch.setattr(fast_path, "write_clipboard", self._write)
        self.router = FastPathRouter(repository=self.repo, confirmation_gate=ConfirmationGate())
        self.router.on_private_use = self.hud.emit_private_use
        self.brain = VertexBrainClient(
            repository=self.repo,
            circuit_breaker=DailyCircuitBreaker(self.repo, daily_cap=50),
            client=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=self._ask_model,
                    generate_content_stream=lambda **request: iter([self._ask_model(**request)]),
                )
            ),
        )

    def _read(self) -> str:
        if isinstance(self.clipboard, Exception):
            raise self.clipboard
        return self.clipboard

    def _write(self, text: str) -> None:
        self.clipboard = text

    def _ask_model(self, **request: Any) -> Any:
        assert self.shown[-1] == "clipboard"  # The HUD shows it before anything is sent
        self.requests.append(request)
        self.while_thinking()
        return SimpleNamespace(
            text=self.answer, function_calls=[], usage_metadata=None,
            candidates=[SimpleNamespace(finish_reason=self.finish_reason, content=None)],
        )

    def say(self, transcript: str) -> str:
        def speak(text: Any, **_kw: Any) -> Any:
            self.spoken.append(text if isinstance(text, str) else " ".join(text))
            return SimpleNamespace(
                chars_used=1, free_tier_remaining=1, cost_inr=0.0, first_audio_ms=1.0
            )

        process_transcript(
            transcript=transcript, stt_ms=0.0, wake_label="test", repo=self.repo, brain=self.brain,
            tts=SimpleNamespace(free_tier_limit=1, speak=speak),
            fast_path=self.router, hud=self.hud,
        )
        return self.spoken[-1]


@pytest.fixture
def jarvis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Jarvis:
    return _Jarvis(tmp_path, monkeypatch)


def test_reading_aloud_uses_no_model_and_leaves_no_trace(jarvis: _Jarvis) -> None:
    assert jarvis.say("Read my clipboard") == "hey send me the file asap"
    assert jarvis.requests == [] and jarvis.shown == ["clipboard", ""]
    assert "asap" not in str(jarvis.repo.list_recent_interactions(limit=5))
    assert jarvis.brain.memory.get_turns() == []


def test_long_text_is_cut(jarvis: _Jarvis) -> None:
    jarvis.clipboard = "word " * 5000
    assert len(jarvis.say("Read my clipboard")) < 650
    jarvis.say("Summarize my clipboard")
    sent = str(jarvis.requests[0]["contents"])
    assert CLIPBOARD_SENT_CHARS <= len(sent) < CLIPBOARD_SENT_CHARS + 300
    assert "Only the first part" in sent
    assert jarvis.say("Rewrite my clipboard") == (
        f"That is too long to rewrite, sir. I can do {CLIPBOARD_REWRITE_CHARS} characters."
    )
    assert len(jarvis.requests) == 1


@pytest.mark.parametrize("command", ["Read", "Summarize", "Rewrite"])
@pytest.mark.parametrize("clipboard", ["Tr0ub4dor&3x", PrivateClipboardError()])
def test_secrets_are_refused_with_a_reason(
    jarvis: _Jarvis, command: str, clipboard: str | Exception
) -> None:
    jarvis.clipboard = clipboard
    assert "password, key or card number" in jarvis.say(f"{command} my clipboard")
    assert jarvis.requests == [] and jarvis.shown == [] and jarvis.clipboard == clipboard


def test_summary_is_sent_once_without_tools_or_memory(jarvis: _Jarvis) -> None:
    jarvis.answer = "Someone wants a file, sir."
    assert jarvis.say("Summarize my clipboard") == "Someone wants a file, sir."
    assert jarvis.requests[0]["config"].tools is None
    assert jarvis.brain.memory.get_turns() == []
    assert jarvis.clipboard == "hey send me the file asap"


def test_rewrite_replaces_the_clipboard_and_can_be_undone(jarvis: _Jarvis) -> None:
    assert jarvis.say("Rewrite my clipboard more formally").startswith("Rewritten, sir.")
    assert jarvis.clipboard == jarvis.answer
    assert "more formally" in str(jarvis.requests[0]["contents"])
    assert jarvis.say("Restore my clipboard") == "Your earlier text is back, sir."
    assert jarvis.clipboard == "hey send me the file asap"
    assert jarvis.say("Restore my clipboard") == "There is nothing to put back, sir."


@pytest.mark.parametrize(
    ("answer", "reason"), [(None, types.FinishReason.SAFETY), ("Kin", types.FinishReason.MAX_TOKENS)]
)
def test_an_unfinished_rewrite_changes_nothing(
    jarvis: _Jarvis, answer: str | None, reason: Any
) -> None:
    jarvis.answer, jarvis.finish_reason = answer, reason
    assert jarvis.say("Rewrite my clipboard") == "I couldn't finish that, sir. Nothing changed."
    assert jarvis.clipboard == "hey send me the file asap"


def test_something_copied_meanwhile_is_not_overwritten(jarvis: _Jarvis) -> None:
    jarvis.while_thinking = lambda: jarvis._write("something new")
    assert "changed in the meantime" in jarvis.say("Rewrite my clipboard")
    assert jarvis.clipboard == "something new"


def test_empty_and_busy_clipboards_are_explained(jarvis: _Jarvis) -> None:
    jarvis.clipboard = ""
    assert jarvis.say("Read my clipboard") == "There is no text on your clipboard, sir."
    jarvis.clipboard = OSError("busy")
    assert jarvis.say("Read my clipboard") == "I couldn't open the clipboard, sir."


_REAL_CLIPBOARD_CHECK = """
import ctypes, sys
sys.path.insert(0, sys.argv[1])
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateWindowStationW.restype = ctypes.c_void_p
user32.SetProcessWindowStation.argtypes = [ctypes.c_void_p]
station = user32.CreateWindowStationW(None, 0, 0x37F, None)
if not station or not user32.SetProcessWindowStation(station):
    sys.exit(77)
name = ctypes.create_unicode_buffer(256)
user32.GetUserObjectInformationW.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p
]
user32.GetUserObjectInformationW(station, 2, name, 512, None)
if name.value.lower() in ("", "winsta0"):
    sys.exit(77)  # Without a clipboard of our own, leave the user's alone
user32.OpenClipboard(None)
user32.EmptyClipboard()  # An earlier run may have left its text in this one
user32.CloseClipboard()
from backend.system_tools import clipboard
assert clipboard.read_clipboard() == ""
text = "first line\\nsecond \\u0928\\u092e\\u0938\\u094d\\u0924\\u0947 \\U0001f600"
clipboard.write_clipboard(text)
assert clipboard.read_clipboard() == text.replace("\\n", "\\r\\n")
user32.OpenClipboard(None)
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GlobalAlloc.restype = ctypes.c_void_p
name = "ExcludeClipboardContentFromMonitorProcessing"
user32.SetClipboardData(user32.RegisterClipboardFormatW(name), kernel32.GlobalAlloc(2, 4))
user32.CloseClipboard()
try:
    clipboard.read_clipboard()
except clipboard.PrivateClipboardError:
    print("clipboard ok")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard only")
def test_real_windows_clipboard_in_a_separate_one() -> None:
    """Runs in its own window station, which has its own clipboard, so the user's is untouched."""
    root = str(Path(__file__).parent.parent)
    done = subprocess.run(
        [sys.executable, "-c", _REAL_CLIPBOARD_CHECK, root],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if done.returncode == 77:
        pytest.skip("Could not create a separate clipboard")
    assert done.stdout.strip() == "clipboard ok", done.stderr
