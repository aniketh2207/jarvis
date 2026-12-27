"""Unit tests for Phase 1 modules: circuit breaker, Vertex client, audio scrubbing, and CLI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from google.genai import types

from backend.audio.stream import SingleAudioStream
from backend.audio.stt import SpeechToText
from backend.audio.tts import TTSResult
from backend.brain.circuit_breaker import DailyCapExceededError, DailyCircuitBreaker
from backend.brain.vertex_client import VertexBrainClient
from backend.db.repository import JarvisRepository
from backend.main import main as cli_main, process_transcript


class _FakeModelsAPI:
    def __init__(self, reply_text: str = "Systems nominal, sir.") -> None:
        self.calls: list[dict] = []
        self.reply_text = reply_text

    def generate_content(self, *, model: str, contents: str, config: types.GenerateContentConfig):
        self.calls.append({"model": model, "contents": contents, "config": config})
        usage = SimpleNamespace(
            prompt_token_count=100,
            candidates_token_count=20,
            thoughts_token_count=4,
            cached_content_token_count=0,
        )
        return SimpleNamespace(text=self.reply_text, usage_metadata=usage)


class _FakeGenAIClient:
    def __init__(self, reply_text: str = "Systems nominal, sir.") -> None:
        self.models = _FakeModelsAPI(reply_text=reply_text)


@dataclass
class _FakeTTS:
    repository: JarvisRepository
    free_tier_limit: int = 1_000_000
    spoken: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.spoken = []

    def speak(self, text: str, *, interaction_id: int | None = None, mic_stream=None) -> TTSResult:
        self.spoken.append(text)
        chars = len(text.strip())
        before = self.repository.get_monthly_tts_chars()
        usd, inr = self.repository.calculate_tts_cost(
            tts_chars=chars,
            monthly_chars_used_before=before,
            fx_rate_inr=86.50,
            free_tier_limit=self.free_tier_limit,
        )
        self.repository.log_cost(
            service="cloud_tts",
            model_or_voice="en-GB-Chirp3-HD-Charon",
            interaction_id=interaction_id,
            tts_chars=chars,
            cost_usd=usd,
            cost_inr=inr,
            fx_rate_inr=86.50,
        )
        used = before + chars
        return TTSResult(
            voice_name="en-GB-Chirp3-HD-Charon",
            chars_used=chars,
            monthly_chars_used=used,
            free_tier_remaining=max(0, self.free_tier_limit - used),
            cost_usd=usd,
            cost_inr=inr,
            first_audio_ms=120.0,
            latency_ms=450.0,
        )


def test_circuit_breaker_blocks_at_daily_cap(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=2)

    assert breaker.check_allowed() == (0, 2)
    repo.log_cost(service="vertex_ai", model_or_voice="gemini-4-hydrogen")
    assert breaker.remaining() == 1
    repo.log_cost(service="vertex_ai", model_or_voice="gemini-4-hydrogen")
    assert breaker.remaining() == 0

    with pytest.raises(DailyCapExceededError, match="2/2"):
        breaker.check_allowed()


def test_vertex_client_enforces_minimal_thinking_and_logs_cost(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=10)
    fake_client = _FakeGenAIClient("Voice systems check passed.")
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-4-hydrogen",
        fx_rate_inr=86.50,
        client=fake_client,
    )

    interaction_id = repo.log_interaction(
        raw_transcript="run a voice systems check",
        route="vertex_ai",
        status="ok",
    )
    resp = brain.generate_reply("run a voice systems check", interaction_id=interaction_id)

    assert resp.text == "Voice systems check passed."
    assert resp.input_tokens == 100
    assert resp.output_tokens == 20
    assert resp.thought_tokens == 4
    assert resp.cost_inr > 0.0

    # Verify thinking_level=MINIMAL was passed to Vertex AI
    sent_cfg = fake_client.models.calls[0]["config"]
    assert sent_cfg.thinking_config.thinking_level == types.ThinkingLevel.MINIMAL

    summary = repo.get_monthly_summary()
    assert summary["vertex_calls"] == 1
    assert summary["total_input_tokens"] == 100
    assert summary["total_output_tokens"] == 20
    assert summary["total_thought_tokens"] == 4


def test_vertex_client_falls_back_to_low_if_minimal_unsupported(tmp_path: Path) -> None:
    from google.genai.errors import ClientError

    class _RejectMinimalModelsAPI:
        def __init__(self) -> None:
            self.levels: list[types.ThinkingLevel] = []

        def generate_content(self, *, model: str, contents: str, config: types.GenerateContentConfig):
            level = config.thinking_config.thinking_level
            self.levels.append(level)
            if level == types.ThinkingLevel.MINIMAL:
                raise ClientError(
                    400,
                    {"error": {"message": "thinking_level MINIMAL is not supported by this model"}},
                )
            usage = SimpleNamespace(
                prompt_token_count=50,
                candidates_token_count=10,
                thoughts_token_count=200,
                cached_content_token_count=0,
            )
            return SimpleNamespace(text="Hydrogen fallback ok.", usage_metadata=usage)

    repo = JarvisRepository(tmp_path / "jarvis.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=10)
    fake_models = _RejectMinimalModelsAPI()
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-4-hydrogen",
        client=SimpleNamespace(models=fake_models),
    )

    resp = brain.generate_reply("systems check")
    assert resp.text == "Hydrogen fallback ok."
    assert fake_models.levels == [types.ThinkingLevel.MINIMAL, types.ThinkingLevel.LOW]
    assert resp.thought_tokens == 200

    summary = repo.get_monthly_summary()
    assert summary["vertex_calls"] == 1
    assert summary["total_input_tokens"] == 50
    assert summary["total_output_tokens"] == 10
    assert summary["total_thought_tokens"] == 200


def test_single_audio_stream_ring_buffer_and_mute() -> None:
    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=512, pre_roll_seconds=0.1)
    chunk = np.arange(512, dtype=np.int16).reshape(-1, 1)

    stream._callback(chunk, 512, None, 0)  # type: ignore[arg-type]
    assert stream.snapshot_ring().shape[0] == 512
    assert stream.read_frame(timeout=0.1) is not None

    stream.mute_input()
    stream._callback(chunk, 512, None, 0)  # type: ignore[arg-type]
    assert stream.snapshot_ring().size == 0
    assert stream.read_frame(timeout=0.05) is None

    stream.unmute_input()
    stream._callback(chunk, 512, None, 0)  # type: ignore[arg-type]
    assert stream.snapshot_ring().shape[0] == 512


def test_stt_scrubs_audio_buffer_after_transcribe() -> None:
    captured_kwargs: dict[str, object] = {}

    def _fake_transcribe(*args: object, **kwargs: object) -> tuple[list[SimpleNamespace], None]:
        captured_kwargs.update(kwargs)
        return ([SimpleNamespace(text="hello jarvis")], None)

    # Distilled Whisper models must NOT receive initial_prompt (prevents empty output bug)
    stt = SpeechToText.__new__(SpeechToText)
    stt.model_name = "distil-medium.en"
    stt.device = "cpu"
    stt.compute_type = "int8"
    stt.beam_size = 3
    stt.initial_prompt = "Jarvis, go to sleep"
    stt._backend = "whisper"
    stt._model = SimpleNamespace(transcribe=_fake_transcribe)

    audio = np.ones(1600, dtype=np.float32) * 0.25
    text, latency = stt.transcribe(audio)
    assert text == "hello jarvis"
    assert latency >= 0.0
    assert captured_kwargs["beam_size"] == 3
    assert captured_kwargs["condition_on_previous_text"] is False
    assert "initial_prompt" not in captured_kwargs
    assert np.all(audio == 0.0)

    # Standard (non-distilled) Whisper models should receive initial_prompt
    captured_kwargs.clear()
    stt.model_name = "small.en"
    audio2 = np.ones(1600, dtype=np.float32) * 0.25
    stt.transcribe(audio2)
    assert captured_kwargs["initial_prompt"] == "Jarvis, go to sleep"
    assert np.all(audio2 == 0.0)


def test_process_transcript_and_cost_report_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "jarvis_cli.db"
    repo = JarvisRepository(db_file)
    breaker = DailyCircuitBreaker(repo, daily_cap=50)
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-4-hydrogen",
        fx_rate_inr=86.50,
        client=_FakeGenAIClient("All systems operational."),
    )
    tts = _FakeTTS(repository=repo)

    process_transcript(
        transcript="run a voice systems check",
        stt_ms=250.0,
        wake_label="openwakeword:hey_jarvis",
        repo=repo,
        brain=brain,
        tts=tts,  # type: ignore[arg-type]
    )

    out = capsys.readouterr().out
    assert "[WAKE: openwakeword:hey_jarvis]" in out
    assert "[TRANSCRIPT: 'run a voice systems check']" in out
    assert "[ROUTE: vertex_ai]" in out
    assert "[RESPONSE: 'All systems operational.']" in out
    assert "[COST ₹" in out
    assert "monthly remaining: 999,976 / 1,000,000" in out

    monkeypatch.setenv("DB_PATH", str(db_file))
    exit_code = cli_main(["--cost-report"])
    assert exit_code == 0
    report_out = capsys.readouterr().out
    assert "Total Commands          : 1" in report_out
    assert "Chirp 3: HD Chars Used  : 24 / 1,000,000" in report_out


def test_salutation_and_sir_instruction() -> None:
    from datetime import datetime
    from backend.brain.vertex_client import build_system_instruction, local_salutation

    assert local_salutation(datetime(2026, 12, 13, 9, 0)) == "Good morning"
    assert local_salutation(datetime(2026, 12, 13, 14, 0)) == "Good afternoon"
    assert local_salutation(datetime(2026, 12, 13, 18, 7)) == "Good evening"

    prompt = build_system_instruction(datetime(2026, 12, 13, 18, 7))
    assert "Good evening" in prompt
    assert "December 13, 2026 at 06:07 PM" in prompt
    assert "'sir'" in prompt

    no_greet_prompt = build_system_instruction(
        datetime(2026, 12, 13, 18, 7),
        include_salutation=False,
    )
    assert "Do NOT begin with a time-of-day salutation" in no_greet_prompt
    assert "'sir'" in no_greet_prompt


def test_settled_facts_are_answered_and_live_facts_are_not() -> None:
    from backend.brain.vertex_client import build_system_instruction

    for include_salutation in (True, False):
        prompt = build_system_instruction(include_salutation=include_salutation)
        assert "Answer settled general knowledge" in prompt
        assert "You cannot look up live facts in this reply" in prompt
        assert "never state one, not even from earlier replies" in prompt


def test_capture_utterance_handles_quiet_mic_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("openwakeword")
    from backend.audio import wake_word

    monkeypatch.setattr(wake_word, "play_wake_chime", lambda **kwargs: None)

    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    session = wake_word.WakeWordSession(
        stream,
        engine="openwakeword",
        vad_silence_timeout_s=0.12,
        speech_start_timeout_s=0.5,
        max_utterance_seconds=1.0,
    )
    session.noise_floor_rms = 5.0
    # Simulate Silero VAD recognizing speech on the quiet 220 Hz frames and silence on low frames
    monkeypatch.setattr(
        session.vad,
        "predict",
        lambda chunk, frame_size=480: 0.65 if float(np.max(np.abs(chunk))) > 100 else 0.05,
    )

    # Push 8 quiet-speech frames (~RMS 140) followed by 12 silent frames (~RMS 3)
    t = np.linspace(0.0, 0.03, 480, endpoint=False)
    speech = (200.0 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.int16).reshape(-1, 1)
    silence = np.full((480, 1), 3, dtype=np.int16)

    for _ in range(8):
        stream._callback(speech, 480, None, 0)  # type: ignore[arg-type]
    for _ in range(12):
        stream._callback(silence, 480, None, 0)  # type: ignore[arg-type]

    audio_f32 = session.capture_utterance(debug=False, play_chime=False)
    assert audio_f32.size >= 480 * 6
    assert float(np.max(np.abs(audio_f32))) >= 0.1

    # Verify a transient 2-frame click/pop does NOT trigger capture
    for _ in range(2):
        stream._callback(speech, 480, None, 0)  # type: ignore[arg-type]
    for _ in range(6):
        stream._callback(silence, 480, None, 0)  # type: ignore[arg-type]

    transient_audio = session.capture_utterance(debug=False, play_chime=False)
    assert transient_audio.size == 0
    session.close()


def test_handle_wake_only_greets_and_logs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from backend.main import handle_wake_only

    repo = JarvisRepository(tmp_path / "jarvis.db")
    tts = _FakeTTS(repository=repo)

    greeting = handle_wake_only(
        wake_label="openwakeword:hey_jarvis",
        repo=repo,
        tts=tts,  # type: ignore[arg-type]
    )

    assert greeting is not None and greeting.endswith(", sir.")
    assert tts.spoken == [greeting]
    out = capsys.readouterr().out
    assert "[WAKE-ONLY]" in out
    summary = repo.get_monthly_summary()
    assert summary["total_interactions"] == 1
    assert summary["vertex_calls"] == 0
    assert summary["tts_calls"] == 1


def test_is_dismissal_or_noise_filters_zero_cost() -> None:
    from backend.main import is_dismissal_or_noise

    assert is_dismissal_or_noise("Thank you.") == (True, "dismissal")
    assert is_dismissal_or_noise("That's all, thanks") == (True, "dismissal")
    assert is_dismissal_or_noise("That's all.") == (True, "dismissal")
    assert is_dismissal_or_noise("Go to sleep!") == (True, "dismissal")
    assert is_dismissal_or_noise("uh") == (True, "noise")
    assert is_dismissal_or_noise("ok") == (True, "noise")
    assert is_dismissal_or_noise("Thank you for watching.") == (True, "noise")
    assert is_dismissal_or_noise("Okay, thank you very much Jarvis!") == (True, "dismissal")
    assert is_dismissal_or_noise("Alright, that's all for now.") == (True, "dismissal")
    assert is_dismissal_or_noise("How do I stop a Windows process?") == (False, "")
    assert is_dismissal_or_noise("What time is it?") == (False, "")
    assert is_dismissal_or_noise("Run a voice systems check") == (False, "")


def test_handle_dismissal_predefined_reply_zero_cost(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from backend.main import DISMISSAL_RESPONSES, handle_dismissal

    repo = JarvisRepository(tmp_path / "jarvis.db")
    tts = _FakeTTS(repository=repo)

    reply = handle_dismissal(
        transcript="Thank you",
        stt_ms=110.0,
        repo=repo,
        tts=tts,  # type: ignore[arg-type]
    )

    assert reply in DISMISSAL_RESPONSES
    assert tts.spoken == [reply]
    out = capsys.readouterr().out
    assert "[ROUTE: local_fast_path]" in out
    assert "[COST ₹0.0000]" in out

    summary = repo.get_monthly_summary()
    assert summary["total_interactions"] == 1
    assert summary["vertex_calls"] == 0
    assert summary["tts_calls"] == 1
    assert summary["total_cost_inr"] == 0.0


def test_greeting_cooldown_one_hour_and_wake_only_within_window(tmp_path: Path) -> None:
    from backend.main import GreetingCooldown, handle_wake_only

    cooldown = GreetingCooldown(cooldown_seconds=3600.0)
    assert cooldown.should_greet(now=100.0) is True
    cooldown.mark_used(now=100.0)

    # Within 1 hour (3599s later) -> no salutation
    assert cooldown.should_greet(now=3699.0) is False

    # Reset timer on reuse at t=2000 -> still suppressed at t=5000 (3000s later)
    cooldown.mark_used(now=2000.0)
    assert cooldown.should_greet(now=5000.0) is False

    # After 1 full hour idle (3600s later) -> greet again
    assert cooldown.should_greet(now=5600.0) is True

    repo = JarvisRepository(tmp_path / "jarvis.db")
    tts = _FakeTTS(repository=repo)
    reply_within = handle_wake_only(
        wake_label="openwakeword:hey_jarvis",
        repo=repo,
        tts=tts,  # type: ignore[arg-type]
        include_salutation=False,
    )
    assert reply_within is None
    assert tts.spoken == []


def test_process_transcript_never_calls_vertex_on_dismissal(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=50)
    fake_client = _FakeGenAIClient("Should never be called")
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-3.5-flash-lite",
        client=fake_client,
    )
    tts = _FakeTTS(repository=repo)

    process_transcript(
        transcript="Okay, thank you Jarvis!",
        stt_ms=100.0,
        wake_label="openwakeword:hey_jarvis",
        repo=repo,
        brain=brain,
        tts=tts,  # type: ignore[arg-type]
    )

    from backend.main import DISMISSAL_RESPONSES

    assert fake_client.models.calls == []
    assert len(tts.spoken) == 1
    assert tts.spoken[0] in DISMISSAL_RESPONSES
    summary = repo.get_monthly_summary()
    assert summary["vertex_calls"] == 0
    assert summary["tts_calls"] == 1
    assert summary["total_cost_inr"] == 0.0


def _listen_after_wake_word(
    monkeypatch: pytest.MonkeyPatch, sounds: str, *, play_chime: bool = True
) -> list[int]:
    """Capture 30 ms chunks (s = speech, . = quiet, c = chime) and return those kept."""
    pytest.importorskip("openwakeword")
    from backend.audio import wake_word

    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    session = wake_word.WakeWordSession(
        stream, engine="openwakeword", vad_silence_timeout_s=0.05, speech_start_timeout_s=0.05
    )
    tone = np.sin(2 * np.pi * 880.0 * np.arange(480) / 16000) * 3000
    noise = np.random.default_rng(0).normal(0, 1000, 480)

    def _chime(blocking: bool = False, **_kw: Any) -> None:
        assert not blocking and not stream._muted  # The mic must stay on
        for number, sound in enumerate(sounds):
            chunk = {"s": noise, "c": tone}.get(sound, np.zeros(480)).astype(np.int16)
            chunk[0] = number  # Lets the test see which chunks were kept
            stream._callback(chunk[:, None], 480, None, 0)

    monkeypatch.setattr(wake_word, "play_wake_chime", _chime)
    monkeypatch.setattr(session.vad, "predict", lambda *_a, **_kw: 1.0)
    if not play_chime:
        _chime()
    audio = session.capture_utterance(play_chime=play_chime)
    session.close()
    if audio.size == 0:
        return []
    gain = float(np.max(np.abs(audio))) / (3000 if "s" not in sounds else np.abs(noise).max())
    return [round(float(v) / gain) for v in audio[::480]]


def test_words_spoken_over_the_chime_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = _listen_after_wake_word(monkeypatch, "s" * 30 + "....")
    assert kept[0] == 0


def test_a_pause_after_the_wake_word_cuts_it_off(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = _listen_after_wake_word(monkeypatch, "sssss" + "." * 16 + "s" * 20 + "....")
    assert 5 <= kept[0] <= 21


def test_the_chime_and_wake_word_alone_are_not_a_command(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _listen_after_wake_word(monkeypatch, "sssss....." + "c" * 12 + "." * 10) == []


def test_tts_fallback_guards_double_playback_and_logs_both(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.audio import tts as tts_mod

    repo = JarvisRepository(tmp_path / "jarvis_tts.db")
    engine = tts_mod.ChirpTTS.__new__(tts_mod.ChirpTTS)
    engine.repository = repo
    engine.voice_name = "en-GB-Chirp3-HD-Charon"
    engine.language_code = "en-GB"
    engine.fx_rate_inr = 92.39
    engine.free_tier_limit = 1_000_000

    unary_calls: list[str] = []

    def _fake_unary(text: str, t0: float, on_level: object = None) -> float:
        unary_calls.append(text)
        return 12.0

    monkeypatch.setattr(engine, "_play_unary_fallback", _fake_unary)

    # Case 1: streaming fails AFTER audio started -> no unary fallback, 1 ledger row
    def _fail_after_audio(text: str, t0: float, on_level: object = None) -> float:
        raise tts_mod._StreamInterruptedError(
            RuntimeError("stream cut mid-utterance"),
            emitted_audio=True,
            first_audio_ms=55.0,
        )

    monkeypatch.setattr(engine, "_play_streaming", _fail_after_audio)
    res_mid = engine.speak("Hello sir.")
    assert unary_calls == []
    assert res_mid.first_audio_ms == 55.0
    assert repo.get_monthly_summary()["tts_calls"] == 1

    # Case 2: streaming fails BEFORE any audio -> unary fallback runs, BOTH attempts logged
    def _fail_before_audio(text: str, t0: float, on_level: object = None) -> float:
        raise tts_mod._StreamInterruptedError(
            RuntimeError("upstream unavailable"),
            emitted_audio=False,
            first_audio_ms=None,
        )

    monkeypatch.setattr(engine, "_play_streaming", _fail_before_audio)
    res_pre = engine.speak("Fallback test.")
    assert unary_calls == ["Fallback test."]
    assert res_pre.chars_used == len("Fallback test.") * 2
    assert repo.get_monthly_summary()["tts_calls"] == 3


def test_ring_buffer_numpy_wraparound() -> None:
    stream = SingleAudioStream(sample_rate=1000, channels=1, frame_samples=4, pre_roll_seconds=0.01)
    # capacity = 10 samples
    assert stream._ring_capacity == 10
    f1 = np.arange(1, 7, dtype=np.int16).reshape(-1, 1)  # 1..6
    f2 = np.arange(7, 13, dtype=np.int16).reshape(-1, 1)  # 7..12 -> wraps, keeps 3..12
    stream._callback(f1, 6, None, 0)  # type: ignore[arg-type]
    stream._callback(f2, 6, None, 0)  # type: ignore[arg-type]
    snap = stream.snapshot_ring()
    assert snap.dtype == np.int16
    assert snap.tolist() == [3, 4, 5, 6, 7, 8, 9, 10, 11, 12]


def test_is_dismissal_handles_two_word_all_right_and_got_it() -> None:
    from backend.main import DISMISSAL_RESPONSES, is_dismissal_or_noise, pick_dismissal_response

    for phrase in (
        "All right",
        "Alright.",
        "Take 5",
        "Take five, Jarvis.",
        "Take a break.",
        "Take a breather",
        "At ease.",
        "Stand by",
        "Back to sleep",
        "That's enough.",
        "Catch you later.",
        "All right, thank you.",
        "All right, thanks.",
        "Okay, all right, thank you Jarvis.",
        "Got it, thank you.",
        "All right, good night.",
        "Thank you, all right.",
    ):
        assert is_dismissal_or_noise(phrase) == (True, "dismissal"), phrase

    # Real commands prefixed with "all right" / "alright" must NOT be swallowed
    assert is_dismissal_or_noise("All right, open notepad.") == (False, "")
    assert is_dismissal_or_noise("Alright, check my battery.") == (False, "")
    assert is_dismissal_or_noise("Got something to check") == (False, "")

    # Spontaneous dismissal replies should never repeat immediately back-to-back
    replies = [pick_dismissal_response() for _ in range(12)]
    assert all(r in DISMISSAL_RESPONSES for r in replies)
    assert all(replies[i] != replies[i - 1] for i in range(1, len(replies)))


def test_stt_parakeet_backend_and_ram_scrubbing() -> None:
    from backend.audio.stt import _is_onnx_asr_model

    assert _is_onnx_asr_model("nemo-parakeet-tdt-0.6b-v2") is True
    assert _is_onnx_asr_model("small.en") is False

    seen: list[tuple[int, int]] = []

    def _fake_recognize(audio: np.ndarray, sample_rate: int = 16000) -> str:
        seen.append((int(audio.size), int(sample_rate)))
        return "  Open notepad, sir. "

    stt = SpeechToText.__new__(SpeechToText)
    stt.model_name = "nemo-parakeet-tdt-0.6b-v2"
    stt.device = "cuda"
    stt.compute_type = "int8"
    stt._backend = "onnx_asr"
    stt._model = SimpleNamespace(recognize=_fake_recognize)

    audio = np.ones(1600, dtype=np.float32) * 0.25
    text, latency = stt.transcribe(audio)
    assert text == "Open notepad, sir."
    assert latency >= 0.0
    assert seen == [(1600, 16000)]
    assert np.all(audio == 0.0)


def test_conversation_memory_order_limit_expiry_and_no_tool_payloads(tmp_path: Path) -> None:
    from backend.brain.vertex_client import ConversationMemory
    from backend.router.fast_path import FastPathRouter
    from backend.system_tools.contracts import ConfirmationGate

    mem = ConversationMemory(max_turns=4, idle_ttl_seconds=120.0)
    for i in range(1, 6):
        mem.record(f"user {i}", f"assistant {i}", now=100.0 + i)
    assert len(mem) == 4
    assert mem.get_turns(now=110.0) == [
        ("user 2", "assistant 2"),
        ("user 3", "assistant 3"),
        ("user 4", "assistant 4"),
        ("user 5", "assistant 5"),
    ]
    # Expires after >120s idle
    assert mem.get_turns(now=226.0) == []
    assert len(mem) == 0

    # VertexBrainClient passes plain-text history only (no raw tool payloads) and keeps cost logging unchanged
    repo = JarvisRepository(tmp_path / "jarvis_mem.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=20)
    seen_contents: list[object] = []

    class _MemModelsAPI:
        def generate_content(self, *, model, contents, config):
            seen_contents.append(contents)
            usage = SimpleNamespace(
                prompt_token_count=40,
                candidates_token_count=10,
                thoughts_token_count=0,
                cached_content_token_count=0,
            )
            if len(seen_contents) == 1:
                fc = SimpleNamespace(name="dummy_tool", args={"k": "v"})
                return SimpleNamespace(text=None, function_calls=[fc], candidates=[], usage_metadata=usage)
            return SimpleNamespace(text=f"Reply {len(seen_contents)}, sir.", function_calls=[], candidates=[], usage_metadata=usage)

    class _DummyExecutor:
        gemini_tool = None

        def get_workspace_aliases(self) -> list[str]:
            return []

        def build_gemini_tool(self):
            return None

        def execute(self, name: str, args: dict | None = None) -> dict:
            return {"status": "ok", "action": name, "message": "ok", "data": {"secret_payload": "RAW_DATA"}}

    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-3.5-flash-lite",
        tool_executor=_DummyExecutor(),  # type: ignore[arg-type]
        client=SimpleNamespace(models=_MemModelsAPI()),
    )
    tts = _FakeTTS(repository=repo)
    brain.generate_reply("turn one")
    assert repo.get_daily_vertex_call_count() == 2

    # Fast-path exchange is also recorded in RAM memory
    fp = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    orig_route = fp.route
    fp.route = lambda text: (  # type: ignore[method-assign]
        SimpleNamespace(
            tool_name="volume",
            result={"status": "ok", "action": "volume_mute", "message": "Muted, sir.", "data": {}},
            latency_ms=1.0,
            private=False,
        )
        if text == "mute"
        else orig_route(text)
    )
    process_transcript(
        transcript="mute",
        stt_ms=10.0,
        wake_label="test",
        repo=repo,
        brain=brain,
        tts=tts,  # type: ignore[arg-type]
        fast_path=fp,
    )

    brain.generate_reply("what did I just do")
    latest_contents = seen_contents[-1]
    assert isinstance(latest_contents, list)
    roles = [c.role for c in latest_contents]
    assert roles == ["user", "model", "user", "model", "user"]
    flat_text = " ".join(
        p.text for c in latest_contents for p in c.parts if getattr(p, "text", None)
    )
    assert "RAW_DATA" not in flat_text
    assert "turn one" in flat_text
    assert "mute" in flat_text
    assert "Muted, sir." in flat_text


def test_cloud_timeouts_recover_to_idle_with_hud_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.audio import tts as tts_mod
    from backend.daemon import HudEventBroadcaster

    repo = JarvisRepository(tmp_path / "jarvis_timeout.db")
    breaker = DailyCircuitBreaker(repo, daily_cap=20)
    hud = HudEventBroadcaster()
    toasts: list[dict] = []
    orig_emit_toast = hud.emit_toast
    hud.emit_toast = lambda **kw: (toasts.append(kw) or orig_emit_toast(**kw))  # type: ignore[method-assign]

    class _SlowModels:
        def generate_content(self, *, model, contents, config):
            raise TimeoutError("simulated deadline exceeded")

    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_SlowModels()),
        timeout_s=5.0,
    )
    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    stream.mute_input()
    tts = _FakeTTS(repository=repo)

    process_transcript(
        transcript="explain quantum tunneling",
        stt_ms=10.0,
        wake_label="test",
        repo=repo,
        brain=brain,
        tts=tts,  # type: ignore[arg-type]
        mic_stream=stream,
        hud=hud,
    )
    assert hud.current_state == "idle"
    assert stream._muted is False
    assert toasts[-1]["title"] == "Request Timed Out"

    # TTS timeout skips unary fallback and raises TimeoutError cleanly
    engine = tts_mod.ChirpTTS.__new__(tts_mod.ChirpTTS)
    engine.repository = repo
    engine.voice_name = "en-GB-Chirp3-HD-Charon"
    engine.language_code = "en-GB"
    engine.fx_rate_inr = 92.39
    engine.free_tier_limit = 1_000_000
    engine.timeout_s = 3.0
    fallback_called: list[bool] = []
    monkeypatch.setattr(engine, "_play_unary_fallback", lambda *a, **kw: fallback_called.append(True) or 0.0)
    monkeypatch.setattr(
        engine,
        "_play_streaming",
        lambda *a, **kw: (_ for _ in ()).throw(
            tts_mod._StreamInterruptedError(TimeoutError("deadline"), emitted_audio=False, first_audio_ms=None)
        ),
    )
    with pytest.raises(TimeoutError):
        engine.speak("hello")
    assert fallback_called == []


def test_voice_loop_recovers_from_stt_and_tts_errors_and_clears_stale_trigger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main_mod
    from backend.config import load_settings
    from backend.daemon import HudEventBroadcaster
    from backend.router.fast_path import FastPathRouter
    from backend.system_tools.contracts import ConfirmationGate

    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(tmp_path / "jarvis_recover.db")
    hud = HudEventBroadcaster()
    toasts: list[dict] = []
    orig_emit_toast = hud.emit_toast
    hud.emit_toast = lambda **kw: (toasts.append(kw) or orig_emit_toast(**kw))  # type: ignore[method-assign]

    fake_sd = SimpleNamespace(
        PortAudioError=type("PortAudioError", (Exception,), {}),
        default=SimpleNamespace(device=(0, 0)),
        query_devices=lambda *a, **kw: {"name": "Fake Mic"},
    )
    monkeypatch.setitem(__import__("sys").modules, "sounddevice", fake_sd)

    stt_calls = {"n": 0}
    seen_transcripts: list[str] = []

    class _FlakySTT:
        def __init__(self, **kw) -> None:
            pass

        def warmup(self) -> None:
            pass

        def transcribe(self, audio):
            stt_calls["n"] += 1
            if stt_calls["n"] == 1:
                raise RuntimeError("boom stt")
            if stt_calls["n"] == 2:
                return ("mute", 5.0)
            return ("unmute", 5.0)

    class _FakeStream:
        def __init__(self, **kw) -> None:
            self._muted = False

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def mute_input(self) -> None:
            self._muted = True

        def unmute_input(self) -> None:
            self._muted = False

    wake_calls = {"n": 0}
    trigger_was_cleared: list[bool] = []

    class _FakeWake:
        engine_name = "fake"

        def __init__(self, stream, **kw) -> None:
            self.stream = stream

        def wait_for_wake_word(self, stop_check=None, debug=False, manual_trigger=None):
            wake_calls["n"] += 1
            if manual_trigger is not None:
                trigger_was_cleared.append(not manual_trigger.is_set())
            return wake_calls["n"] <= 3

        def capture_utterance(self, debug=False, play_chime=True, speech_start_timeout_s=None, on_level=None):
            if not play_chime:
                return np.empty(0, dtype=np.float32)
            return np.ones(480, dtype=np.float32)

        def close(self) -> None:
            pass

    tts_calls = {"n": 0}

    class _FlakyTTS:
        free_tier_limit = 1_000_000

        def warmup(self) -> None:
            pass

        def speak(self, text, interaction_id=None, mic_stream=None, on_level=None):
            tts_calls["n"] += 1
            seen_transcripts.append(text)
            if tts_calls["n"] == 1:
                if mic_stream is not None:
                    mic_stream.mute_input()
                raise RuntimeError("boom tts")
            return SimpleNamespace(
                chars_used=len(text),
                free_tier_remaining=1_000_000 - len(text),
                cost_inr=0.0,
                first_audio_ms=5.0,
            )

    fp = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    monkeypatch.setattr(
        "backend.router.fast_path.control_volume",
        lambda op, level=None: {"status": "ok", "action": f"volume_{op}", "message": f"vol {op}", "data": {}},
    )
    monkeypatch.setattr(main_mod, "SpeechToText", _FlakySTT)
    monkeypatch.setattr(main_mod, "SingleAudioStream", _FakeStream)
    monkeypatch.setattr(main_mod, "WakeWordSession", _FakeWake)

    hud.manual_trigger_event.set()
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=10),
        client=_FakeGenAIClient("ok"),
    )
    rc = main_mod.run_voice_loop(
        settings=settings,
        repo=repo,
        brain=brain,
        tts=_FlakyTTS(),  # type: ignore[arg-type]
        fast_path=fp,
        hud=hud,
        max_turns=2,
        stream_reopen_backoff_s=(0.0, 0.0, 0.0, 0.0, 0.0),
    )
    assert rc == 0
    assert trigger_was_cleared[0] is True
    assert stt_calls["n"] == 3
    assert seen_transcripts == ["vol mute", "vol unmute"]
    assert any(t["status"] == "error" for t in toasts)
    assert hud.current_state == "idle"


def test_voice_loop_stream_failure_backoff_reports_not_alive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main_mod
    from backend.config import load_settings
    from backend.daemon import HudEventBroadcaster

    class _FakePAError(Exception):
        pass

    fake_sd = SimpleNamespace(
        PortAudioError=_FakePAError,
        default=SimpleNamespace(device=(0, 0)),
        query_devices=lambda *a, **kw: {"name": "Fake Mic"},
    )
    monkeypatch.setitem(__import__("sys").modules, "sounddevice", fake_sd)

    attempts = {"start": 0}

    class _BrokenStream:
        def __init__(self, **kw) -> None:
            pass

        def start(self) -> None:
            attempts["start"] += 1
            raise _FakePAError("mic unplugged")

        def stop(self) -> None:
            pass

        def unmute_input(self) -> None:
            pass

    class _NoopSTT:
        def __init__(self, **kw) -> None:
            pass

        def warmup(self) -> None:
            pass

    class _NoopTTS:
        def warmup(self) -> None:
            pass

    monkeypatch.setattr(main_mod, "SpeechToText", _NoopSTT)
    monkeypatch.setattr(main_mod, "SingleAudioStream", _BrokenStream)

    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(tmp_path / "jarvis_stream_fail.db")
    hud = HudEventBroadcaster()
    hud.set_voice_loop_alive(True)
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=10),
        client=_FakeGenAIClient("ok"),
    )

    rc = main_mod.run_voice_loop(
        settings=settings,
        repo=repo,
        brain=brain,
        tts=_NoopTTS(),  # type: ignore[arg-type]
        hud=hud,
        stream_reopen_backoff_s=(0.0, 0.0, 0.0, 0.0, 0.0),
    )
    assert rc == 1
    assert attempts["start"] == 6  # initial open + 5 backoff retries
    assert hud.voice_loop_alive is False
    assert "5 reopen attempts" in (hud.voice_loop_error or "")


def test_audio_modules_import_without_portaudio() -> None:
    import subprocess
    import sys

    code = (
        "import sys; sys.modules['sounddevice'] = None; "
        "import backend.audio.stream, backend.audio.tts, backend.audio.wake_word; "
        "print('IMPORT_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "IMPORT_OK" in proc.stdout


def test_stream_wake_only_mode_skips_ring_buffer() -> None:
    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    chunk = np.full((480, 1), 1000, dtype=np.int16)

    stream.enable_wake_only()
    assert stream.wake_only_mode is True
    stream._callback(chunk, 480, None, 0)
    assert stream.snapshot_ring().size == 0
    frame = stream.read_frame(timeout=0.1)
    assert frame is not None and frame.shape == (480,)

    stream.disable_wake_only(keep_muted=True)
    assert stream.wake_only_mode is False
    assert stream._muted is True
    assert stream.read_frame(timeout=0.05) is None


def test_barge_in_monitor_gating_and_interrupt() -> None:
    import threading
    import time

    from backend.audio.wake_word import BargeInMonitor

    stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    scores = [0.95, 0.45, 0.80, 0.30, 0.85, 0.90]
    idx = {"i": 0}

    class _FakeScoreDetector:
        name = "fake:hey_jarvis"
        chunk_samples = 480
        threshold = 0.30
        last_score = 0.0

        def predict_score(self, pcm_int16: np.ndarray) -> float:
            val = scores[idx["i"]] if idx["i"] < len(scores) else 0.0
            idx["i"] += 1
            self.last_score = val
            return val

        def reset(self) -> None:
            pass

    fake_session = SimpleNamespace(
        stream=stream,
        detector=_FakeScoreDetector(),
        noise_floor_rms=10.0,
    )
    cancel_ev = threading.Event()
    tts_lvl = {"v": 0.8}  # effective threshold = min(0.95, 0.30 + 0.20 + 0.08) = 0.58

    def _push() -> None:
        stream._callback(np.full((480, 1), 500, dtype=np.int16), 480, None, 0)

    with BargeInMonitor(
        fake_session,  # type: ignore[arg-type]
        cancel_ev,
        tts_level_getter=lambda: tts_lvl["v"],
        startup_blank_s=0.08,
        threshold_boost=0.20,
        required_hits=2,
    ):
        # 1. Spike during startup blanking window must NOT trigger
        _push()
        time.sleep(0.03)
        assert not cancel_ev.is_set()

        # Wait past blanking window
        time.sleep(0.08)

        # 2. Score 0.45 (< 0.58) -> no trigger
        _push()
        time.sleep(0.03)
        assert not cancel_ev.is_set()

        # 3. Single hit 0.80 followed by 0.30 -> resets streak, no trigger
        _push()
        time.sleep(0.03)
        assert not cancel_ev.is_set()
        _push()
        time.sleep(0.03)
        assert not cancel_ev.is_set()

        # 4. Two consecutive hits (0.85, 0.90) -> triggers cancel_event
        _push()
        time.sleep(0.03)
        assert not cancel_ev.is_set()
        _push()
        assert cancel_ev.wait(timeout=5.0) is True

    assert stream.wake_only_mode is False
    assert stream._muted is True


def test_tts_streaming_stops_early_on_cancel_event_and_logs_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from backend.audio import tts as tts_mod

    repo = JarvisRepository(tmp_path / "jarvis_barge_tts.db")
    engine = tts_mod.ChirpTTS.__new__(tts_mod.ChirpTTS)
    engine.repository = repo
    engine.voice_name = "en-GB-Chirp3-HD-Charon"
    engine.language_code = "en-GB"
    engine.fx_rate_inr = 92.39
    engine.free_tier_limit = 1_000_000
    engine.timeout_s = 5.0

    # Avoid sleeping 250ms in test
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    cancel_ev = threading.Event()
    writes: list[int] = []
    stream_cancelled = {"called": False}

    class _FakeResponses:
        def __init__(self) -> None:
            self._count = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self._count >= 10:
                raise StopIteration
            self._count += 1
            return SimpleNamespace(audio_content=b"\x01\x00" * 1200)

        def cancel(self) -> None:
            stream_cancelled["called"] = True

    class _FakeOutStream:
        def __init__(self, **kw) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def write(self, data: bytes) -> None:
            writes.append(len(data))
            if len(writes) == 2:
                cancel_ev.set()

    fake_sd = SimpleNamespace(RawOutputStream=_FakeOutStream)
    monkeypatch.setitem(__import__("sys").modules, "sounddevice", fake_sd)
    engine._client = SimpleNamespace(streaming_synthesize=lambda **kw: _FakeResponses())
    fallback_called: list[bool] = []
    monkeypatch.setattr(engine, "_play_unary_fallback", lambda *a, **kw: fallback_called.append(True) or 0.0)

    mic_stream = SingleAudioStream(sample_rate=16000, channels=1, frame_samples=480)
    res = engine.speak(
        "This is a long reply that should stop when interrupted.",
        mic_stream=mic_stream,
        cancel_event=cancel_ev,
    )
    assert res.interrupted is True
    assert len(writes) == 2
    assert stream_cancelled["called"] is True
    assert fallback_called == []
    assert repo.get_monthly_summary()["tts_calls"] == 1
    assert mic_stream._muted is False


def test_voice_loop_barge_in_immediately_captures_followup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main_mod
    from backend.config import load_settings
    from backend.daemon import HudEventBroadcaster
    from backend.router.fast_path import FastPathRouter
    from backend.system_tools.contracts import ConfirmationGate

    monkeypatch.setenv("FOLLOW_UP_WINDOW_S", "0")
    monkeypatch.setenv("BARGE_IN_ENABLED", "true")
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    repo = JarvisRepository(tmp_path / "jarvis_barge_loop.db")
    hud = HudEventBroadcaster()

    fake_sd = SimpleNamespace(
        PortAudioError=type("PortAudioError", (Exception,), {}),
        default=SimpleNamespace(device=(0, 0)),
        query_devices=lambda *a, **kw: {"name": "Fake Mic"},
    )
    monkeypatch.setitem(__import__("sys").modules, "sounddevice", fake_sd)

    capture_calls: list[tuple[bool, float | None]] = []
    stt_texts = iter([("mute", 5.0), ("unmute", 5.0)])
    speak_calls = {"n": 0}

    class _FakeSTT:
        def __init__(self, **kw) -> None:
            pass

        def warmup(self) -> None:
            pass

        def transcribe(self, audio):
            return next(stt_texts)

    class _FakeStream:
        def __init__(self, **kw) -> None:
            self._muted = False

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def mute_input(self) -> None:
            self._muted = True

        def unmute_input(self) -> None:
            self._muted = False

    wake_calls = {"n": 0}

    class _FakeWake:
        engine_name = "fake"

        def __init__(self, stream, **kw) -> None:
            self.stream = stream

        def wait_for_wake_word(self, stop_check=None, debug=False, manual_trigger=None):
            wake_calls["n"] += 1
            return wake_calls["n"] == 1

        def capture_utterance(self, debug=False, play_chime=True, speech_start_timeout_s=None, on_level=None):
            capture_calls.append((play_chime, speech_start_timeout_s))
            return np.ones(480, dtype=np.float32)

        def start_barge_in_monitor(self, cancel_event, tts_level_getter=None, **kw):
            import contextlib

            return contextlib.nullcontext()

        def close(self) -> None:
            pass

    class _InterruptingTTS:
        free_tier_limit = 1_000_000

        def warmup(self) -> None:
            pass

        def speak(self, text, interaction_id=None, mic_stream=None, on_level=None, barge_in_factory=None):
            assert barge_in_factory is not None
            speak_calls["n"] += 1
            return SimpleNamespace(
                chars_used=len(text),
                free_tier_remaining=1_000_000 - len(text),
                cost_inr=0.0,
                first_audio_ms=5.0,
                interrupted=(speak_calls["n"] == 1),
            )

    fp = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    monkeypatch.setattr(
        "backend.router.fast_path.control_volume",
        lambda op, level=None: {"status": "ok", "action": f"volume_{op}", "message": f"vol {op}", "data": {}},
    )
    monkeypatch.setattr(main_mod, "SpeechToText", _FakeSTT)
    monkeypatch.setattr(main_mod, "SingleAudioStream", _FakeStream)
    monkeypatch.setattr(main_mod, "WakeWordSession", _FakeWake)

    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=10),
        client=_FakeGenAIClient("ok"),
    )
    rc = main_mod.run_voice_loop(
        settings=settings,
        repo=repo,
        brain=brain,
        tts=_InterruptingTTS(),  # type: ignore[arg-type]
        fast_path=fp,
        hud=hud,
        max_turns=2,
        stream_reopen_backoff_s=(0.0, 0.0, 0.0, 0.0, 0.0),
    )
    assert rc == 0
    assert speak_calls["n"] == 2
    assert capture_calls == [(True, None), (False, settings.speech_start_timeout_s)]
