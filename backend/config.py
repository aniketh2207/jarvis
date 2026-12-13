"""Centralized configuration for Jarvis v1."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHIRP_FREE_TIER_CHARS_PER_MONTH = 1_000_000

STTDevice = Literal["cuda", "cpu"]


def _parse_stt_device(raw: str) -> STTDevice:
    value = raw.strip().lower()
    if value not in ("cuda", "cpu"):
        raise ValueError(f"STT_DEVICE must be 'cuda' or 'cpu', got {raw!r}")
    return value  # type: ignore[return-value]


def _resolve_db_path(raw: str, root: Path) -> Path:
    candidate = Path(raw.strip())
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


@dataclass(frozen=True)
class Settings:
    """Immutable runtime configuration loaded from environment variables."""

    project_root: Path
    db_path: Path
    stt_device: STTDevice
    stt_model: str
    stt_compute_type: str
    audio_sample_rate: int
    audio_channels: int
    usd_to_inr: float
    vertex_daily_cap: int
    google_cloud_project: str | None
    google_cloud_location: str
    vertex_model: str
    tts_voice_name: str
    chirp_free_tier_chars_per_month: int = CHIRP_FREE_TIER_CHARS_PER_MONTH


def load_settings(env_path: Path | None = None) -> Settings:
    """Load configuration from `.env` (if present) and process environment."""
    target_env = env_path if env_path is not None else PROJECT_ROOT / ".env"
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    db_path = _resolve_db_path(os.getenv("DB_PATH", "./data/jarvis.db"), PROJECT_ROOT)
    stt_device = _parse_stt_device(os.getenv("STT_DEVICE", "cuda"))
    stt_model = os.getenv("STT_MODEL", "small.en").strip()
    stt_compute_type = os.getenv("STT_COMPUTE_TYPE", "int8").strip()

    audio_sample_rate = int(os.getenv("AUDIO_SAMPLE_RATE", "16000"))
    audio_channels = int(os.getenv("AUDIO_CHANNELS", "1"))
    if audio_sample_rate <= 0:
        raise ValueError("AUDIO_SAMPLE_RATE must be positive")
    if audio_channels != 1:
        raise ValueError("AUDIO_CHANNELS must be 1 (mono) per single-stream architecture rule")

    usd_to_inr = float(os.getenv("USD_TO_INR", "86.50"))
    if usd_to_inr <= 0:
        raise ValueError("USD_TO_INR must be positive")

    vertex_daily_cap = int(os.getenv("VERTEX_DAILY_CAP", "100"))
    if vertex_daily_cap < 0:
        raise ValueError("VERTEX_DAILY_CAP cannot be negative")

    raw_project = (
        os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT_ID") or ""
    ).strip()
    google_cloud_project = (
        raw_project if raw_project and raw_project != "your-gcp-project-id" else None
    )

    return Settings(
        project_root=PROJECT_ROOT,
        db_path=db_path,
        stt_device=stt_device,
        stt_model=stt_model,
        stt_compute_type=stt_compute_type,
        audio_sample_rate=audio_sample_rate,
        audio_channels=audio_channels,
        usd_to_inr=usd_to_inr,
        vertex_daily_cap=vertex_daily_cap,
        google_cloud_project=google_cloud_project,
        google_cloud_location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1").strip(),
        vertex_model=os.getenv("VERTEX_MODEL", "gemini-4-hydrogen").strip(),
        tts_voice_name=os.getenv("TTS_VOICE_NAME", "en-GB-Chirp3-HD-Charon").strip(),
    )
