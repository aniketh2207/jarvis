"""Unit tests for backend.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.config import CHIRP_FREE_TIER_CHARS_PER_MONTH, load_settings


def test_load_settings_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in (
        "DB_PATH",
        "STT_DEVICE",
        "STT_MODEL",
        "STT_COMPUTE_TYPE",
        "AUDIO_SAMPLE_RATE",
        "AUDIO_CHANNELS",
        "USD_TO_INR",
        "VERTEX_DAILY_CAP",
        "GOOGLE_CLOUD_PROJECT",
        "GCP_PROJECT_ID",
        "GOOGLE_CLOUD_LOCATION",
        "VERTEX_MODEL",
        "VERTEX_INPUT_USD_PER_1M",
        "VERTEX_OUTPUT_USD_PER_1M",
        "VERTEX_CACHED_USD_PER_1M",
        "TTS_VOICE_NAME",
        "HUD_WS_HOST",
        "HUD_WS_PORT",
        "SPEECH_START_TIMEOUT_S",
        "TRANSCRIPT_RETENTION_DAYS",
        "BARGE_IN_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    assert settings.stt_device == "cuda"
    assert settings.stt_model == "distil-medium.en"
    assert settings.stt_compute_type == "int8"
    assert settings.audio_sample_rate == 16000
    assert settings.audio_channels == 1
    assert settings.usd_to_inr == 92.39
    assert settings.vertex_daily_cap == 100
    assert settings.google_cloud_project is None
    assert settings.vertex_model == "gemini-3.5-flash-lite"
    assert settings.vertex_input_usd_per_1m == 0.30
    assert settings.vertex_output_usd_per_1m == 2.50
    assert settings.vertex_cached_usd_per_1m == 0.03
    assert settings.speech_start_timeout_s == 2.5
    assert settings.follow_up_window_s == 5.0
    assert settings.greeting_cooldown_s == 3600.0
    assert settings.hud_ws_host == "127.0.0.1"
    assert settings.hud_ws_port == 8765
    assert settings.transcript_retention_days == 30
    assert settings.barge_in_enabled is True
    assert settings.chirp_free_tier_chars_per_month == CHIRP_FREE_TIER_CHARS_PER_MONTH


def test_load_settings_from_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in ("STT_DEVICE", "USD_TO_INR", "VERTEX_DAILY_CAP", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "STT_DEVICE=cpu\nUSD_TO_INR=88.25\nVERTEX_DAILY_CAP=50\nGOOGLE_CLOUD_PROJECT=my-proj-123\n",
        encoding="utf-8",
    )

    settings = load_settings(env_path=env_file)
    assert settings.stt_device == "cpu"
    assert settings.usd_to_inr == 88.25
    assert settings.vertex_daily_cap == 50
    assert settings.google_cloud_project == "my-proj-123"


def test_invalid_stt_device_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("STT_DEVICE", "tpu")
    with pytest.raises(ValueError, match="STT_DEVICE"):
        load_settings(env_path=tmp_path / "nonexistent.env")


def test_invalid_audio_channels_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AUDIO_CHANNELS", "2")
    with pytest.raises(ValueError, match="AUDIO_CHANNELS"):
        load_settings(env_path=tmp_path / "nonexistent.env")


def test_placeholder_project_becomes_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "your-gcp-project-id")
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    assert settings.google_cloud_project is None


def test_model_rate_card_and_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in (
        "VERTEX_MODEL",
        "VERTEX_INPUT_USD_PER_1M",
        "VERTEX_OUTPUT_USD_PER_1M",
        "VERTEX_CACHED_USD_PER_1M",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("VERTEX_MODEL", "gemini-helium")
    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    assert settings.vertex_input_usd_per_1m == 1.50
    assert settings.vertex_output_usd_per_1m == 7.50
    assert settings.vertex_cached_usd_per_1m == 0.075

    monkeypatch.setenv("VERTEX_OUTPUT_USD_PER_1M", "8.25")
    override_settings = load_settings(env_path=tmp_path / "nonexistent.env")
    assert override_settings.vertex_input_usd_per_1m == 1.50
    assert override_settings.vertex_output_usd_per_1m == 8.25


def test_non_loopback_hud_ws_host_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for bad_host in ("0.0.0.0", "192.168.1.10", "::", "example.com"):
        monkeypatch.setenv("HUD_WS_HOST", bad_host)
        with pytest.raises(ValueError, match="loopback"):
            load_settings(env_path=tmp_path / "nonexistent.env")

    for good_host in ("127.0.0.1", "localhost", "::1", "127.0.0.2"):
        monkeypatch.setenv("HUD_WS_HOST", good_host)
        settings = load_settings(env_path=tmp_path / "nonexistent.env")
        assert settings.hud_ws_host == good_host


def test_transcript_retention_days_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TRANSCRIPT_RETENTION_DAYS", "0")
    with pytest.raises(ValueError, match="TRANSCRIPT_RETENTION_DAYS"):
        load_settings(env_path=tmp_path / "nonexistent.env")


def test_wake_word_session_default_speech_start_timeout() -> None:
    import inspect
    from backend.audio.wake_word import WakeWordSession

    sig = inspect.signature(WakeWordSession.__init__)
    assert sig.parameters["speech_start_timeout_s"].default == 2.5


def test_barge_in_enabled_flag_parsing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BARGE_IN_ENABLED", "false")
    assert load_settings(env_path=tmp_path / "nonexistent.env").barge_in_enabled is False
    monkeypatch.setenv("BARGE_IN_ENABLED", "maybe")
    with pytest.raises(ValueError, match="BARGE_IN_ENABLED"):
        load_settings(env_path=tmp_path / "nonexistent.env")
