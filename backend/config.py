"""Centralized configuration for Jarvis v1."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHIRP_FREE_TIER_CHARS_PER_MONTH = 1_000_000
DEFAULT_USD_TO_INR = 92.39
# Google Search grounding for Gemini 3 and newer (checked 2026-12-24): billed per search, not per
# question, and free up to a monthly number of searches.
WEB_SEARCH_USD_EACH = 14.0 / 1000
WEB_SEARCHES_FREE_PER_MONTH = 5000
DEFAULT_VERTEX_MODEL = "gemini-3.5-flash-lite"

# Vertex AI global-endpoint token rates: (input_usd_per_1m, output_usd_per_1m, cached_usd_per_1m)
MODEL_RATE_CARD_USD_PER_1M: dict[str, tuple[float, float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
    "gemini-3.5-flash": (1.50, 9.00, 0.15),
    "gemini-helium": (1.50, 7.50, 0.075),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-2.5-flash-lite": (0.10, 0.40, 0.025),
    "gemini-2.5-flash": (0.30, 2.50, 0.075),
}


def resolve_model_rates(model_name: str) -> tuple[float, float, float]:
    """Lookup (input, output, cached) USD-per-1M rates for a Vertex model name.

    Matches exact names first, then longest prefix (e.g., versioned model IDs).
    Falls back to the default model's rate card if unrecognized.
    """
    normalized = model_name.strip().lower()
    if normalized in MODEL_RATE_CARD_USD_PER_1M:
        return MODEL_RATE_CARD_USD_PER_1M[normalized]
    for key in sorted(MODEL_RATE_CARD_USD_PER_1M, key=len, reverse=True):
        if normalized.startswith(key):
            return MODEL_RATE_CARD_USD_PER_1M[key]
    return MODEL_RATE_CARD_USD_PER_1M[DEFAULT_VERTEX_MODEL]

STTDevice = Literal["cuda", "cpu"]
QuietHours = tuple[clock_time, clock_time]


def _parse_stt_device(raw: str) -> STTDevice:
    value = raw.strip().lower()
    if value not in ("cuda", "cpu"):
        raise ValueError(f"STT_DEVICE must be 'cuda' or 'cpu', got {raw!r}")
    return value  # type: ignore[return-value]


def _parse_bool(name: str, default: str) -> bool:
    value = os.getenv(name, default).strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be a boolean, got {value!r}")


def parse_quiet_hours(raw: str) -> QuietHours | None:
    """Read "22:00-07:00"; an empty value means there are no quiet hours."""
    if not raw.strip():
        return None
    try:
        start, end = (datetime.strptime(part.strip(), "%H:%M").time() for part in raw.split("-"))
    except ValueError:
        raise ValueError(f"QUIET_HOURS must look like 22:00-07:00, got {raw!r}") from None
    return start, end


def _is_loopback_host(host: str) -> bool:
    """Return True only for loopback hostnames/addresses (localhost, 127.0.0.0/8, ::1)."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _resolve_path(raw: str, root: Path) -> Path:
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
    wake_word_engine: str
    picovoice_access_key: str | None
    wake_word_sensitivity: float
    vad_silence_timeout_s: float
    speech_start_timeout_s: float
    max_utterance_seconds: float
    follow_up_window_s: float
    greeting_cooldown_s: float
    usd_to_inr: float
    vertex_daily_cap: int
    vertex_input_usd_per_1m: float
    vertex_output_usd_per_1m: float
    vertex_cached_usd_per_1m: float
    google_cloud_project: str | None
    google_cloud_location: str
    vertex_model: str
    tts_voice_name: str
    hud_ws_host: str
    hud_ws_port: int
    chirp_free_tier_chars_per_month: int = CHIRP_FREE_TIER_CHARS_PER_MONTH
    transcript_retention_days: int = 30
    barge_in_enabled: bool = True
    quiet_media: bool = True
    echo_cancel: bool = True
    notes_export_dir: Path | None = None
    notes_retention_days: int = 0
    web_answers: bool = True
    web_daily_cap: int = 20
    screen_questions: bool = True
    watch_daily_pictures: int = 60
    spoken_alerts: bool = True
    quiet_hours: QuietHours | None = None


def load_settings(env_path: Path | None = None) -> Settings:
    """Load configuration from `.env` (if present) and process environment."""
    target_env = env_path if env_path is not None else PROJECT_ROOT / ".env"
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    db_path = _resolve_path(os.getenv("DB_PATH", "./data/jarvis.db"), PROJECT_ROOT)
    stt_device = _parse_stt_device(os.getenv("STT_DEVICE", "cuda"))
    stt_model = os.getenv("STT_MODEL", "small.en").strip()
    stt_compute_type = os.getenv("STT_COMPUTE_TYPE", "int8").strip()

    audio_sample_rate = int(os.getenv("AUDIO_SAMPLE_RATE", "16000"))
    audio_channels = int(os.getenv("AUDIO_CHANNELS", "1"))
    if audio_sample_rate <= 0:
        raise ValueError("AUDIO_SAMPLE_RATE must be positive")
    if audio_channels != 1:
        raise ValueError("AUDIO_CHANNELS must be 1 (mono) per single-stream architecture rule")

    raw_wake_engine = os.getenv("WAKE_WORD_ENGINE", "auto").strip().lower()
    if raw_wake_engine not in ("auto", "porcupine", "openwakeword"):
        raise ValueError(
            f"WAKE_WORD_ENGINE must be 'auto', 'porcupine', or 'openwakeword', got {raw_wake_engine!r}"
        )
    raw_pv_key = os.getenv("PICOVOICE_ACCESS_KEY", "").strip()
    picovoice_access_key = raw_pv_key if raw_pv_key else None
    wake_word_sensitivity = float(os.getenv("WAKE_WORD_SENSITIVITY", "0.22"))
    if not (0.0 < wake_word_sensitivity <= 1.0):
        raise ValueError("WAKE_WORD_SENSITIVITY must be in (0.0, 1.0]")

    vad_silence_timeout_s = float(os.getenv("VAD_SILENCE_TIMEOUT_S", "1.3"))
    if vad_silence_timeout_s <= 0:
        raise ValueError("VAD_SILENCE_TIMEOUT_S must be positive")
    speech_start_timeout_s = float(os.getenv("SPEECH_START_TIMEOUT_S", "2.5"))
    if speech_start_timeout_s <= 0:
        raise ValueError("SPEECH_START_TIMEOUT_S must be positive")
    max_utterance_seconds = float(os.getenv("MAX_UTTERANCE_SECONDS", "15.0"))
    if max_utterance_seconds <= 0:
        raise ValueError("MAX_UTTERANCE_SECONDS must be positive")
    follow_up_window_s = float(os.getenv("FOLLOW_UP_WINDOW_S", "5.0"))
    if follow_up_window_s < 0:
        raise ValueError("FOLLOW_UP_WINDOW_S cannot be negative")
    greeting_cooldown_s = float(os.getenv("GREETING_COOLDOWN_S", "3600"))
    if greeting_cooldown_s < 0:
        raise ValueError("GREETING_COOLDOWN_S cannot be negative")

    usd_to_inr = float(os.getenv("USD_TO_INR", str(DEFAULT_USD_TO_INR)))
    if usd_to_inr <= 0:
        raise ValueError("USD_TO_INR must be positive")

    vertex_daily_cap = int(os.getenv("VERTEX_DAILY_CAP", "100"))
    if vertex_daily_cap < 0:
        raise ValueError("VERTEX_DAILY_CAP cannot be negative")

    vertex_model = os.getenv("VERTEX_MODEL", DEFAULT_VERTEX_MODEL).strip() or DEFAULT_VERTEX_MODEL
    default_in_rate, default_out_rate, default_cached_rate = resolve_model_rates(vertex_model)
    vertex_input_usd_per_1m = float(
        os.getenv("VERTEX_INPUT_USD_PER_1M") or default_in_rate
    )
    vertex_output_usd_per_1m = float(
        os.getenv("VERTEX_OUTPUT_USD_PER_1M") or default_out_rate
    )
    vertex_cached_usd_per_1m = float(
        os.getenv("VERTEX_CACHED_USD_PER_1M") or default_cached_rate
    )

    raw_project = (
        os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT_ID") or ""
    ).strip()
    google_cloud_project = (
        raw_project if raw_project and raw_project != "your-gcp-project-id" else None
    )

    hud_ws_host = os.getenv("HUD_WS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if not _is_loopback_host(hud_ws_host):
        raise ValueError(
            f"HUD_WS_HOST must be a loopback address (127.0.0.1, ::1, or localhost), got {hud_ws_host!r}"
        )
    hud_ws_port = int(os.getenv("HUD_WS_PORT", "8765"))
    if not (1 <= hud_ws_port <= 65535):
        raise ValueError("HUD_WS_PORT must be in [1, 65535]")

    transcript_retention_days = int(os.getenv("TRANSCRIPT_RETENTION_DAYS", "30"))
    if transcript_retention_days < 1:
        raise ValueError("TRANSCRIPT_RETENTION_DAYS must be at least 1")

    raw_notes_dir = os.getenv("NOTES_EXPORT_DIR", "").strip()
    notes_export_dir = _resolve_path(raw_notes_dir, PROJECT_ROOT) if raw_notes_dir else None
    notes_retention_days = int(os.getenv("NOTES_RETENTION_DAYS", "0"))
    if notes_retention_days < 0:
        raise ValueError("NOTES_RETENTION_DAYS cannot be negative (0 keeps notes forever)")

    web_daily_cap = int(os.getenv("WEB_DAILY_CAP", "20"))
    if web_daily_cap < 0:
        raise ValueError("WEB_DAILY_CAP cannot be negative")

    watch_daily_pictures = int(os.getenv("WATCH_DAILY_PICTURES", "60"))
    if watch_daily_pictures < 0:
        raise ValueError("WATCH_DAILY_PICTURES cannot be negative")

    return Settings(
        project_root=PROJECT_ROOT,
        db_path=db_path,
        stt_device=stt_device,
        stt_model=stt_model,
        stt_compute_type=stt_compute_type,
        audio_sample_rate=audio_sample_rate,
        audio_channels=audio_channels,
        wake_word_engine=raw_wake_engine,
        picovoice_access_key=picovoice_access_key,
        wake_word_sensitivity=wake_word_sensitivity,
        vad_silence_timeout_s=vad_silence_timeout_s,
        speech_start_timeout_s=speech_start_timeout_s,
        max_utterance_seconds=max_utterance_seconds,
        follow_up_window_s=follow_up_window_s,
        greeting_cooldown_s=greeting_cooldown_s,
        usd_to_inr=usd_to_inr,
        vertex_daily_cap=vertex_daily_cap,
        vertex_input_usd_per_1m=vertex_input_usd_per_1m,
        vertex_output_usd_per_1m=vertex_output_usd_per_1m,
        vertex_cached_usd_per_1m=vertex_cached_usd_per_1m,
        google_cloud_project=google_cloud_project,
        google_cloud_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global").strip(),
        vertex_model=vertex_model,
        tts_voice_name=os.getenv("TTS_VOICE_NAME", "en-GB-Chirp3-HD-Charon").strip(),
        hud_ws_host=hud_ws_host,
        hud_ws_port=hud_ws_port,
        transcript_retention_days=transcript_retention_days,
        barge_in_enabled=_parse_bool("BARGE_IN_ENABLED", default="true"),
        quiet_media=_parse_bool("QUIET_MEDIA", default="true"),
        echo_cancel=_parse_bool("ECHO_CANCEL", default="true"),
        notes_export_dir=notes_export_dir,
        notes_retention_days=notes_retention_days,
        web_answers=_parse_bool("WEB_ANSWERS", default="true"),
        web_daily_cap=web_daily_cap,
        screen_questions=_parse_bool("SCREEN_QUESTIONS", default="true"),
        watch_daily_pictures=watch_daily_pictures,
        spoken_alerts=_parse_bool("SPOKEN_ALERTS", default="true"),
        quiet_hours=parse_quiet_hours(os.getenv("QUIET_HOURS", "22:00-07:00")),
    )
