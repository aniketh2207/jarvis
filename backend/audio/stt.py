"""Faster-Whisper speech-to-text wrapper with CUDA/CPU toggle and RAM scrubbing."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import numpy as np


def register_nvidia_venv_dlls() -> list[str]:
    """Register pip-installed NVIDIA CUDA/cuDNN DLL folders on Windows if present."""
    added: list[str] = []
    if os.name != "nt":
        return added

    venv_site = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if not venv_site.exists():
        return added

    for bin_dir in sorted(venv_site.glob("*/bin")):
        if bin_dir.is_dir():
            resolved = str(bin_dir.resolve())
            os.add_dll_directory(resolved)
            os.environ["PATH"] = resolved + os.pathsep + os.environ.get("PATH", "")
            added.append(resolved)
    return added


class SpeechToText:
    """Offline Faster-Whisper transcription engine with instant CPU/CUDA config toggle."""

    def __init__(
        self,
        model_name: str = "small.en",
        device: str = "cuda",
        compute_type: str = "int8",
    ) -> None:
        if device == "cuda":
            register_nvidia_venv_dlls()

        from faster_whisper import WhisperModel

        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self._model = WhisperModel(model_name, device=device, compute_type=compute_type)

    def warmup(self) -> None:
        """Run a short silent warm-up inference so first live utterance has low latency."""
        dummy = np.zeros(8000, dtype=np.float32)
        try:
            segments, _ = self._model.transcribe(
                dummy, language="en", vad_filter=False, beam_size=1
            )
            list(segments)
        finally:
            dummy.fill(0.0)

    def transcribe(self, audio_f32: np.ndarray) -> tuple[str, float]:
        """Transcribe 16 kHz float32 audio and scrub raw PCM from RAM immediately.

        Returns `(transcript_text, latency_ms)`.
        """
        if audio_f32.size == 0:
            return ("", 0.0)

        t0 = time.perf_counter()
        try:
            segments, _ = self._model.transcribe(
                audio_f32,
                language="en",
                vad_filter=False,
                beam_size=1,
            )
            transcript = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return (transcript, latency_ms)
        finally:
            # Never keep raw microphone PCM buffers in RAM after transcription
            if audio_f32.size > 0:
                audio_f32.fill(0.0)
