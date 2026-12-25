"""Speech-to-text wrapper supporting Parakeet (ONNX) and Faster-Whisper with CUDA/CPU toggle."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_WHISPER_INITIAL_PROMPT = (
    "Jarvis, Hey Jarvis, go to sleep, stand by, at ease, take five, take a break, "
    "all right, thank you, volume, mute, unmute, brightness, play, pause, next track, "
    "previous track, lock the screen, Focus Assist, open workspace, in the background, "
    "set a timer, add minutes, snooze, cancel the timer, remind me, take a note, "
    "add buy milk to my to-do list, my to-dos, mark done, summarize my notes, "
    "Cursor, VS Code, Chrome, Edge, Notepad, Calculator, File Explorer, "
    "Windows Terminal, Task Manager, CPU, RAM, disk, battery, cost summary."
)


def build_vocabulary_hint(
    routine_names: Iterable[str] = (), profile_names: Iterable[str] = ()
) -> str:
    """Return the words Whisper should expect, including names the user made up."""
    routines = "".join(f" Run {name}." for name in routine_names)
    profiles = "".join(f" Open YouTube in my {name} profile." for name in profile_names)
    return DEFAULT_WHISPER_INITIAL_PROMPT + routines + profiles


def _is_onnx_asr_model(model_name: str) -> bool:
    """Return True if `model_name` selects an onnx-asr model (e.g., NVIDIA Parakeet)."""
    lowered = model_name.strip().lower()
    return (
        lowered.startswith("nemo-")
        or "parakeet" in lowered
        or "canary" in lowered
        or lowered.startswith("gigaam-")
    )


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
    """Offline STT engine supporting NVIDIA Parakeet (onnx-asr) and Faster-Whisper."""

    def __init__(
        self,
        model_name: str = "small.en",
        device: str = "cuda",
        compute_type: str = "int8",
        beam_size: int = 3,
        initial_prompt: str = DEFAULT_WHISPER_INITIAL_PROMPT,
    ) -> None:
        if device == "cuda":
            register_nvidia_venv_dlls()

        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.beam_size = max(1, int(beam_size))
        self.initial_prompt = initial_prompt
        self._model: Any

        if _is_onnx_asr_model(model_name):
            import onnx_asr

            self._backend = "onnx_asr"
            quantization = "int8" if "int8" in compute_type.lower() else None
            providers = (
                ["CUDAExecutionProvider", "CPUExecutionProvider"]
                if device == "cuda"
                else ["CPUExecutionProvider"]
            )
            try:
                self._model = onnx_asr.load_model(
                    model_name,
                    quantization=quantization,
                    providers=providers,
                )
            except Exception as exc:
                if device == "cuda":
                    logger.warning(
                        "Failed to load %s on CUDA (%s); falling back to CPUExecutionProvider",
                        model_name,
                        exc,
                    )
                    self._model = onnx_asr.load_model(
                        model_name,
                        quantization=quantization,
                        providers=["CPUExecutionProvider"],
                    )
                else:
                    raise
        else:
            from faster_whisper import WhisperModel

            self._backend = "whisper"
            self._model = WhisperModel(model_name, device=device, compute_type=compute_type)

    def warmup(self) -> None:
        """Run a short silent warm-up inference so first live utterance has low latency."""
        dummy = np.zeros(8000, dtype=np.float32)
        try:
            if getattr(self, "_backend", "whisper") == "onnx_asr":
                _ = self._model.recognize(dummy, sample_rate=16000)
            else:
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
            if getattr(self, "_backend", "whisper") == "onnx_asr":
                raw = self._model.recognize(audio_f32, sample_rate=16000)
                transcript = str(raw or "").strip()
            else:
                # Distilled Whisper models (e.g. distil-medium.en) can collapse to empty
                # output when given a long initial_prompt, so only pass it to standard models.
                transcribe_kwargs: dict[str, Any] = {
                    "language": "en",
                    "vad_filter": False,
                    "beam_size": getattr(self, "beam_size", 3),
                    "condition_on_previous_text": False,
                }
                if "distil" not in self.model_name.lower():
                    prompt = getattr(self, "initial_prompt", DEFAULT_WHISPER_INITIAL_PROMPT)
                    if prompt:
                        transcribe_kwargs["initial_prompt"] = prompt
                segments, _ = self._model.transcribe(audio_f32, **transcribe_kwargs)
                transcript = " ".join(
                    seg.text.strip() for seg in segments if seg.text.strip()
                ).strip()
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return (transcript, latency_ms)
        finally:
            # Never keep raw microphone PCM buffers in RAM after transcription
            if audio_f32.size > 0:
                audio_f32.fill(0.0)
