"""Offline wake-word listener, chime playback, and VAD utterance capture."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable, Protocol

import numpy as np

from backend.audio.echo_cancel import EchoCanceller
from backend.audio.stream import SingleAudioStream

logger = logging.getLogger(__name__)


# What is left of media after echo cancelling is slightly more often mistaken for the wake word
CLEANED_SOUND_MIN_SCORE = 0.35
PRE_SPEECH_CHUNKS = 12  # 360 ms at 30 ms per chunk
WAKE_TAIL_CHUNKS = 8
CHIME_WINDOW_CHUNKS = 40  # The chime is over by then, even with a slow speaker
CHIME_TONES_HZ = (587.33, 880.00)  # D5, A5


def is_chime(chunk: np.ndarray, sample_rate: int = 16000) -> bool:
    """Return True when most of the sound in a chunk is one of the chime's two tones."""
    signal = chunk.astype(np.float32)
    energy = float(np.sum(signal**2))
    if energy <= 0:
        return False
    angles = 2.0 * np.pi * np.arange(signal.size) / sample_rate
    tone_energy = sum(
        abs(np.sum(signal * np.exp(-1j * hz * angles))) ** 2 * 2 / signal.size
        for hz in CHIME_TONES_HZ
    )
    return bool(tone_energy >= 0.6 * energy)


def command_start(speech_flags: list[bool]) -> int:
    """Return where to begin in the audio kept from before speech was detected.

    Always keep the last 360 ms. Keep more only while it is unbroken speech, so a pause
    after "Hey Jarvis" cuts the wake word off.
    """
    start = max(0, len(speech_flags) - PRE_SPEECH_CHUNKS)
    while start > 0 and any(speech_flags[max(0, start - 3) : start]):
        start -= 1
    return start


def play_wake_chime(sample_rate: int = 24000, blocking: bool = False) -> None:
    """Play a brief, non-blocking-safe local confirmation chime in memory."""
    import sounddevice as sd

    t1 = np.linspace(0.0, 0.065, int(sample_rate * 0.065), endpoint=False, dtype=np.float32)
    t2 = np.linspace(0.0, 0.095, int(sample_rate * 0.095), endpoint=False, dtype=np.float32)
    fade1 = np.hanning(len(t1) * 2)[: len(t1)].astype(np.float32)
    fade2 = np.linspace(1.0, 0.0, len(t2), dtype=np.float32)
    tone1 = 0.16 * np.sin(2.0 * np.pi * CHIME_TONES_HZ[0] * t1) * fade1  # D5
    tone2 = 0.18 * np.sin(2.0 * np.pi * CHIME_TONES_HZ[1] * t2) * fade2  # A5
    chime = np.concatenate([tone1, tone2]).astype(np.float32)
    sd.play(chime, samplerate=sample_rate, blocking=blocking)


def play_timer_chime() -> None:
    """Play the chime twice so a finished timer sounds different from the wake chime."""
    for _ in range(2):
        play_wake_chime(blocking=True)


class _WakeEngine(Protocol):
    name: str
    chunk_samples: int

    def process_chunk(self, pcm_int16: np.ndarray) -> bool:
        ...

    def reset(self) -> None:
        ...

    def close(self) -> None:
        ...


class _OpenWakeWordEngine:
    """Offline openWakeWord detector using the built-in hey_jarvis ONNX model."""

    def __init__(self, threshold: float = 0.3) -> None:
        import openwakeword.utils
        from openwakeword.model import Model

        self.threshold = threshold
        self.min_score = 0.0
        self.chunk_samples = 1280  # 80 ms @ 16 kHz
        self.name = "openwakeword:hey_jarvis"
        self.last_score = 0.0

        try:
            self._model = Model(
                wakeword_models=["hey_jarvis"],
                inference_framework="onnx",
                vad_threshold=0,
            )
        except Exception:
            openwakeword.utils.download_models(model_names=["hey_jarvis"])
            self._model = Model(
                wakeword_models=["hey_jarvis"],
                inference_framework="onnx",
                vad_threshold=0,
            )
        self._cooldown_until = 0.0

    def predict_score(self, pcm_int16: np.ndarray) -> float:
        """Return the raw Hey Jarvis wake-word score without triggering cooldown or reset."""
        scores = self._model.predict(pcm_int16)
        score = float(scores.get("hey_jarvis", 0.0))
        self.last_score = score
        return score

    def process_chunk(self, pcm_int16: np.ndarray) -> bool:
        now = time.monotonic()
        score = self.predict_score(pcm_int16)
        if now < self._cooldown_until:
            return False
        if score >= max(self.threshold, self.min_score):
            self._cooldown_until = now + 1.5
            self._model.reset()
            return True
        return False

    def reset(self) -> None:
        self._model.reset()

    def close(self) -> None:
        pass


class _PorcupineEngine:
    """Offline Picovoice Porcupine detector for the exact 'Jarvis' keyword."""

    def __init__(self, access_key: str, sensitivity: float = 0.5) -> None:
        import pvporcupine

        self._porcupine = pvporcupine.create(
            access_key=access_key,
            keywords=["jarvis"],
            sensitivities=[sensitivity],
        )
        self.chunk_samples = int(self._porcupine.frame_length)
        self.name = "porcupine:jarvis"

    def process_chunk(self, pcm_int16: np.ndarray) -> bool:
        keyword_index = self._porcupine.process(pcm_int16.tolist())
        return keyword_index >= 0

    def reset(self) -> None:
        pass

    def close(self) -> None:
        self._porcupine.delete()


def _create_wake_engine(
    engine: str,
    picovoice_access_key: str | None,
    sensitivity: float,
) -> _WakeEngine:
    resolved = engine
    if resolved == "auto":
        resolved = "porcupine" if picovoice_access_key else "openwakeword"

    if resolved == "porcupine":
        if not picovoice_access_key:
            raise ValueError(
                "WAKE_WORD_ENGINE='porcupine' requires PICOVOICE_ACCESS_KEY to be set"
            )
        return _PorcupineEngine(access_key=picovoice_access_key, sensitivity=sensitivity)

    if resolved == "openwakeword":
        return _OpenWakeWordEngine(threshold=sensitivity)

    raise ValueError(f"Unsupported wake word engine: {engine!r}")


class WakeWordSession:
    """Shares one SingleAudioStream between wake-word detection and VAD utterance capture."""

    def __init__(
        self,
        stream: SingleAudioStream,
        *,
        engine: str = "auto",
        picovoice_access_key: str | None = None,
        sensitivity: float = 0.5,
        vad_silence_timeout_s: float = 1.3,
        max_utterance_seconds: float = 15.0,
        speech_start_timeout_s: float = 2.5,
        echo_canceller: EchoCanceller | None = None,
    ) -> None:
        from openwakeword.vad import VAD

        self.stream = stream
        self.echo_canceller = echo_canceller
        self.detector = _create_wake_engine(engine, picovoice_access_key, sensitivity)
        self.vad = VAD()
        self.vad_frame_samples = 480  # 30 ms @ 16 kHz
        self.vad_silence_timeout_s = vad_silence_timeout_s
        self.max_utterance_seconds = max_utterance_seconds
        self.speech_start_timeout_s = speech_start_timeout_s
        self.noise_floor_rms = 8.0
        self.last_capture_debug: dict[str, float] = {}

    @property
    def engine_name(self) -> str:
        return self.detector.name

    def wait_for_wake_word(
        self,
        stop_check: object = None,
        debug: bool = False,
        manual_trigger: object = None,
    ) -> bool:
        """Block until wake word is detected, manual_trigger is set, or stop_check returns True."""
        chunk_size = self.detector.chunk_samples
        acc = np.empty(0, dtype=np.int16)
        self.detector.reset()
        last_debug_log = time.monotonic()
        peak_rms = 0.0
        peak_score = 0.0

        while True:
            if callable(stop_check) and stop_check():
                return False
            if manual_trigger is not None and manual_trigger.is_set():
                manual_trigger.clear()
                del acc
                return True

            frame = self.stream.read_frame(timeout=0.25)
            if frame is None:
                continue
            if self.echo_canceller is not None:
                frame = self.echo_canceller.process(frame, self.stream.last_frame_start)

            acc = np.concatenate([acc, frame]) if acc.size else frame
            while acc.shape[0] >= chunk_size:
                chunk = acc[:chunk_size]
                acc = acc[chunk_size:]
                rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
                if rms < max(35.0, self.noise_floor_rms * 2.5):
                    self.noise_floor_rms = 0.92 * self.noise_floor_rms + 0.08 * rms
                if debug:
                    peak_rms = max(peak_rms, rms)
                # Boost quiet laptop mics for wake-word feature extraction
                wake_gain = min(8.0, max(1.0, 40.0 / max(self.noise_floor_rms, 5.0)))
                wake_chunk = (
                    np.clip(chunk.astype(np.float32) * wake_gain, -32767.0, 32767.0).astype(np.int16)
                    if wake_gain > 1.05
                    else chunk
                )
                if self.echo_canceller is not None:
                    self.detector.min_score = (
                        CLEANED_SOUND_MIN_SCORE if self.echo_canceller.is_removing else 0.0
                    )
                triggered = self.detector.process_chunk(wake_chunk)
                if debug:
                    score = float(getattr(self.detector, "last_score", 0.0))
                    peak_score = max(peak_score, score)
                    now = time.monotonic()
                    if score >= 0.05 or (now - last_debug_log) >= 1.0:
                        print(
                            f"  [wake-debug] rms={peak_rms:.1f} | hey_jarvis_score={peak_score:.3f}",
                            flush=True,
                        )
                        peak_rms = 0.0
                        peak_score = 0.0
                        last_debug_log = now
                if triggered:
                    del acc
                    return True

    def capture_utterance(
        self,
        debug: bool = False,
        play_chime: bool = True,
        speech_start_timeout_s: float | None = None,
        on_level: object = None,
    ) -> np.ndarray:
        """Optionally play wake chime, then capture a spoken command until VAD silence timeout.

        Returns 1D float32 audio in [-1.0, 1.0] (or empty array if no speech detected).
        """
        if play_chime:  # The mic stays on, so words spoken over the chime are kept
            play_wake_chime(blocking=False)

        start_timeout = (
            self.speech_start_timeout_s
            if speech_start_timeout_s is None
            else speech_start_timeout_s
        )

        self.vad.reset_states()
        vad_chunk = self.vad_frame_samples
        acc = np.empty(0, dtype=np.int16)

        # The end of "Hey Jarvis" and the chime must not count as the start of a command, but
        # that audio is kept in case the command began straight away.
        ignore_chunks = WAKE_TAIL_CHUNKS if play_chime else 0
        # Keep ~360ms pre-speech buffer so initial consonants aren't clipped
        pre_speech_chunks: deque[np.ndarray] = deque(maxlen=PRE_SPEECH_CHUNKS + ignore_chunks)
        pre_speech_flags: deque[bool] = deque(maxlen=pre_speech_chunks.maxlen)
        chime_chunks = CHIME_WINDOW_CHUNKS if play_chime else 0
        captured_chunks: list[np.ndarray] = []

        speech_started = False
        consecutive_speech = 0
        speech_frame_count = 0
        last_speech_chunk_idx = 0
        start_time = time.monotonic()
        last_speech_time = start_time
        peak_rms = 0.0
        peak_vad = 0.0

        # Boost quiet laptop mics when feeding Silero VAD so low-gain int16 speech scores accurately
        preamp_gain = min(16.0, max(1.0, 80.0 / max(self.noise_floor_rms, 5.0)))
        min_speech_rms = max(22.0, self.noise_floor_rms * 3.0)

        if debug:
            print(
                f"  [capture-debug] listening (noise_floor={self.noise_floor_rms:.1f}, "
                f"min_rms={min_speech_rms:.1f}, preamp={preamp_gain:.1f}x)...",
                flush=True,
            )

        try:
            while True:
                now = time.monotonic()
                if now - start_time >= self.max_utterance_seconds:
                    break
                if not speech_started and (now - start_time) >= start_timeout:
                    break
                if speech_started and (now - last_speech_time) >= self.vad_silence_timeout_s:
                    break

                frame = self.stream.read_frame(timeout=0.15)
                if frame is None:
                    continue

                acc = np.concatenate([acc, frame]) if acc.size else frame
                while acc.shape[0] >= vad_chunk:
                    chunk = acc[:vad_chunk]
                    acc = acc[vad_chunk:]

                    rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
                    if callable(on_level):
                        norm_lvl = max(0.0, min(1.0, (rms - self.noise_floor_rms) / 350.0))
                        on_level(norm_lvl)
                    boosted = np.clip(
                        chunk.astype(np.float32) * preamp_gain, -32767.0, 32767.0
                    ).astype(np.int16)
                    vad_score = float(self.vad.predict(boosted, frame_size=vad_chunk))
                    peak_rms = max(peak_rms, rms)
                    peak_vad = max(peak_vad, vad_score)

                    # Require both energy above noise floor AND Silero VAD speech agreement
                    is_speech = rms >= min_speech_rms and vad_score >= 0.30

                    if chime_chunks > 0:
                        chime_chunks -= 1
                        is_speech = is_speech and not is_chime(chunk)

                    if not speech_started:
                        pre_speech_chunks.append(chunk)
                        pre_speech_flags.append(is_speech)
                        if ignore_chunks > 0:
                            ignore_chunks -= 1
                        elif is_speech:
                            consecutive_speech += 1
                            if consecutive_speech >= 3:
                                speech_started = True
                                speech_frame_count = consecutive_speech
                                last_speech_time = time.monotonic()
                                begin = command_start(list(pre_speech_flags))
                                captured_chunks.extend(list(pre_speech_chunks)[begin:])
                                pre_speech_chunks.clear()
                                last_speech_chunk_idx = len(captured_chunks)
                        else:
                            consecutive_speech = 0
                    else:
                        captured_chunks.append(chunk)
                        if is_speech:
                            speech_frame_count += 1
                            last_speech_time = time.monotonic()
                            last_speech_chunk_idx = len(captured_chunks)

            self.last_capture_debug = {
                "peak_rms": round(peak_rms, 1),
                "peak_vad": round(peak_vad, 3),
                "noise_floor": round(self.noise_floor_rms, 1),
                "speech_frames": float(speech_frame_count),
            }

            # Reject transient noises/taps shorter than ~180 ms (6 frames) of real speech
            if not captured_chunks or speech_frame_count < 6:
                return np.empty(0, dtype=np.float32)

            # Trim excess trailing silence while keeping ~240 ms (8 frames) tail padding
            tail_end = min(len(captured_chunks), last_speech_chunk_idx + 8)
            pcm = np.concatenate(captured_chunks[:tail_end])
            audio_f32 = (pcm.astype(np.float32) / 32768.0).copy()
            pcm.fill(0)
            del pcm

            # Normalize quiet microphone captures so STT transcribes cleanly
            peak_amp = float(np.max(np.abs(audio_f32)))
            if 1e-4 < peak_amp < 0.5:
                audio_f32 *= min(20.0, 0.5 / peak_amp)

            return audio_f32
        finally:
            if callable(on_level):
                on_level(0.0)
            captured_chunks.clear()
            pre_speech_chunks.clear()
            del acc
            self.stream.clear_buffers()

    def start_barge_in_monitor(
        self,
        cancel_event: threading.Event,
        tts_level_getter: Callable[[], float] | None = None,
        *,
        startup_blank_s: float = 0.30,
        threshold_boost: float = 0.20,
        required_hits: int = 2,
    ) -> BargeInMonitor:
        """Create a context manager that monitors only the wake-word engine during TTS."""
        return BargeInMonitor(
            self,
            cancel_event,
            tts_level_getter=tts_level_getter,
            startup_blank_s=startup_blank_s,
            threshold_boost=threshold_boost,
            required_hits=required_hits,
        )

    def close(self) -> None:
        self.detector.close()


class BargeInMonitor:
    """Runs only the wake-word engine on the single mic stream while TTS plays.

    Reduces speaker self-triggers with:
    - a startup blanking window (ignores initial chime/Bluetooth spike),
    - an elevated threshold while speaking, raised further with real-time TTS RMS,
    - consecutive-hit confirmation for score-based engines (openWakeWord), and
    - wake-only stream mode so TTS audio never enters the STT pre-roll ring buffer.
    """

    def __init__(
        self,
        session: WakeWordSession,
        cancel_event: threading.Event,
        tts_level_getter: Callable[[], float] | None = None,
        *,
        startup_blank_s: float = 0.30,
        threshold_boost: float = 0.20,
        required_hits: int = 2,
    ) -> None:
        self.session = session
        self.cancel_event = cancel_event
        self.tts_level_getter = tts_level_getter
        self.startup_blank_s = max(0.0, float(startup_blank_s))
        self.threshold_boost = max(0.0, float(threshold_boost))
        self.required_hits = max(1, int(required_hits))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        detector = self.session.detector
        stream = self.session.stream
        chunk_size = detector.chunk_samples
        acc = np.empty(0, dtype=np.int16)
        started_at = time.monotonic()
        consecutive_hits = 0
        has_score_api = callable(getattr(detector, "predict_score", None))
        base_threshold = float(getattr(detector, "threshold", 0.30))

        while not self._stop.is_set() and not self.cancel_event.is_set():
            frame = stream.read_frame(timeout=0.05)
            if frame is None:
                continue

            acc = np.concatenate([acc, frame]) if acc.size else frame
            while acc.shape[0] >= chunk_size and not self._stop.is_set() and not self.cancel_event.is_set():
                chunk = acc[:chunk_size]
                acc = acc[chunk_size:]
                wake_gain = min(8.0, max(1.0, 40.0 / max(self.session.noise_floor_rms, 5.0)))
                wake_chunk = (
                    np.clip(chunk.astype(np.float32) * wake_gain, -32767.0, 32767.0).astype(np.int16)
                    if wake_gain > 1.05
                    else chunk
                )

                elapsed = time.monotonic() - started_at
                if has_score_api:
                    score = float(detector.predict_score(wake_chunk))
                    if elapsed < self.startup_blank_s:
                        consecutive_hits = 0
                        continue
                    tts_lvl = (
                        max(0.0, min(1.0, float(self.tts_level_getter())))
                        if self.tts_level_getter is not None
                        else 0.0
                    )
                    effective_threshold = min(
                        0.95,
                        base_threshold + self.threshold_boost + 0.10 * tts_lvl,
                    )
                    if score >= effective_threshold:
                        consecutive_hits += 1
                        if consecutive_hits >= self.required_hits:
                            logger.info(
                                "Barge-in detected (score=%.3f >= %.3f, hits=%d)",
                                score,
                                effective_threshold,
                                consecutive_hits,
                            )
                            self.cancel_event.set()
                            return
                    else:
                        consecutive_hits = 0
                else:
                    triggered = bool(detector.process_chunk(wake_chunk))
                    if elapsed < self.startup_blank_s:
                        continue
                    if triggered:
                        logger.info("Barge-in detected (%s)", detector.name)
                        self.cancel_event.set()
                        return

    def __enter__(self) -> BargeInMonitor:
        self._stop.clear()
        self.session.detector.reset()
        self.session.stream.enable_wake_only()
        self._thread = threading.Thread(
            target=self._run,
            name="jarvis-barge-in",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=1.0)
        self.session.detector.reset()
        self.session.stream.disable_wake_only(keep_muted=True)
