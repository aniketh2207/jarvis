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
        "TTS_VOICE_NAME",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = load_settings(env_path=tmp_path / "nonexistent.env")
    assert settings.stt_device == "cuda"
    assert settings.stt_model == "small.en"
    assert settings.stt_compute_type == "int8"
    assert settings.audio_sample_rate == 16000
    assert settings.audio_channels == 1
    assert settings.usd_to_inr == 86.50
    assert settings.vertex_daily_cap == 100
    assert settings.google_cloud_project is None
    assert settings.vertex_model == "gemini-3.5-flash-lite"
    assert settings.speech_start_timeout_s == 1.1
    assert settings.follow_up_window_s == 5.0
    assert settings.greeting_cooldown_s == 3600.0
    assert settings.hud_ws_host == "127.0.0.1"
    assert settings.hud_ws_port == 8765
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
