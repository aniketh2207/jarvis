"""Google Cloud Chirp 3: HD TTS synthesis, direct audio playback, and free-tier accounting."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

import google.auth
import numpy as np
from google.cloud import texttospeech

from backend.audio.stream import SingleAudioStream
from backend.config import CHIRP_FREE_TIER_CHARS_PER_MONTH, DEFAULT_USD_TO_INR
from backend.db.repository import JarvisRepository

logger = logging.getLogger(__name__)

CHIRP_SAMPLE_RATE_HZ = 24000
DEFAULT_TTS_TIMEOUT_S = 15.0
STILL_ARRIVING_EXTRA_S = 30.0  # A reply still being written may take longer to read out


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name or "deadline" in name


class _StreamInterruptedError(RuntimeError):
    """Raised when streaming_synthesize fails, carrying whether audio had already started."""

    def __init__(self, original: Exception, *, emitted_audio: bool, first_audio_ms: float | None) -> None:
        super().__init__(str(original))
        self.original = original
        self.emitted_audio = emitted_audio
        self.first_audio_ms = first_audio_ms


@dataclass(frozen=True)
class TTSResult:
    """Outcome and metered cost metrics for a single TTS synthesis + playback."""

    voice_name: str
    chars_used: int
    monthly_chars_used: int
    free_tier_remaining: int
    cost_usd: float
    cost_inr: float
    first_audio_ms: float
    latency_ms: float
    interrupted: bool = False


class _SpokenSentences:
    """Sentences that may still be arriving; remembers which ones were already sent."""

    def __init__(self, sentences: Iterable[str]) -> None:
        self._sentences = iter(sentences)
        self._lock = threading.Lock()  # Google's client reads them on its own thread
        self._given_up = False
        self.sent: list[str] = []

    def _take(self) -> str | None:
        sentence = next(self._sentences, None)
        if sentence is not None:
            self.sent.append(sentence)
        return sentence

    def __iter__(self) -> Iterator[str]:
        while True:
            with self._lock:
                sentence = None if self._given_up else self._take()
            if sentence is None:
                return
            yield sentence + " "

    def everything(self) -> str:
        """Stop the streaming attempt, wait for the rest and return the whole text."""
        self._given_up = True
        with self._lock:
            while self._take() is not None:
                pass
        return " ".join(self.sent)


class ChirpTTS:
    """Google Cloud Chirp 3: HD synthesizer that streams directly to speakers with zero disk writes."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        voice_name: str = "en-GB-Chirp3-HD-Charon",
        fx_rate_inr: float = DEFAULT_USD_TO_INR,
        free_tier_limit: int = CHIRP_FREE_TIER_CHARS_PER_MONTH,
        timeout_s: float = DEFAULT_TTS_TIMEOUT_S,
    ) -> None:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        self._client = texttospeech.TextToSpeechClient(credentials=credentials)
        self.repository = repository
        self.voice_name = voice_name
        self.language_code = "-".join(voice_name.split("-")[:2]) or "en-GB"
        self.fx_rate_inr = fx_rate_inr
        self.free_tier_limit = free_tier_limit
        self.timeout_s = max(1.0, float(timeout_s))

    def warmup(self) -> None:
        """Pre-open the gRPC channel with a zero-cost metadata request."""
        try:
            self._client.list_voices(
                language_code=self.language_code,
                timeout=min(5.0, getattr(self, "timeout_s", DEFAULT_TTS_TIMEOUT_S)),
            )
        except Exception as exc:
            logger.debug("Chirp TTS warmup skipped: %s", exc)

    def _stream_requests(
        self, text: str | _SpokenSentences
    ) -> Iterator[texttospeech.StreamingSynthesizeRequest]:
        config = texttospeech.StreamingSynthesizeConfig(
            voice=texttospeech.VoiceSelectionParams(
                language_code=self.language_code,
                name=self.voice_name,
            ),
            streaming_audio_config=texttospeech.StreamingAudioConfig(
                audio_encoding=texttospeech.AudioEncoding.PCM,
                sample_rate_hertz=CHIRP_SAMPLE_RATE_HZ,
            ),
        )
        yield texttospeech.StreamingSynthesizeRequest(streaming_config=config)
        for piece in (text,) if isinstance(text, str) else text:
            yield texttospeech.StreamingSynthesizeRequest(
                input=texttospeech.StreamingSynthesisInput(text=piece)
            )

    def _play_streaming(
        self,
        text: str | _SpokenSentences,
        t0: float,
        on_level: Callable[[float], None] | None = None,
        *,
        cancel_event: threading.Event | None = None,
        on_tts_rms: Callable[[float], None] | None = None,
    ) -> float:
        first_audio_ms: float | None = None
        chunk_bytes = 2400  # 50 ms @ 24 kHz int16 for responsive barge-in cutoff
        try:
            import sounddevice as sd

            responses = self._client.streaming_synthesize(
                requests=self._stream_requests(text),
                timeout=getattr(self, "timeout_s", DEFAULT_TTS_TIMEOUT_S)
                + (0.0 if isinstance(text, str) else STILL_ARRIVING_EXTRA_S),
            )
            with sd.RawOutputStream(
                samplerate=CHIRP_SAMPLE_RATE_HZ,
                channels=1,
                dtype="int16",
            ) as out_stream:
                stopped = False
                for response in responses:
                    if cancel_event is not None and cancel_event.is_set():
                        stopped = True
                        break
                    audio_bytes = response.audio_content
                    if not audio_bytes:
                        continue
                    if first_audio_ms is None:
                        first_audio_ms = (time.perf_counter() - t0) * 1000.0
                    for i in range(0, len(audio_bytes), chunk_bytes):
                        if cancel_event is not None and cancel_event.is_set():
                            stopped = True
                            break
                        slice_bytes = audio_bytes[i : i + chunk_bytes]
                        if on_level is not None or on_tts_rms is not None:
                            samples = np.frombuffer(slice_bytes, dtype=np.int16)
                            if samples.size > 0:
                                rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
                                norm_lvl = min(1.0, rms / 5000.0)
                                if on_level is not None:
                                    on_level(norm_lvl)
                                if on_tts_rms is not None:
                                    on_tts_rms(norm_lvl)
                        out_stream.write(slice_bytes)
                    if stopped:
                        break
                if stopped:
                    cancel_fn = getattr(responses, "cancel", None)
                    if callable(cancel_fn):
                        try:
                            cancel_fn()
                        except Exception:
                            pass
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                return first_audio_ms if first_audio_ms is not None else (time.perf_counter() - t0) * 1000.0
            raise _StreamInterruptedError(
                exc,
                emitted_audio=first_audio_ms is not None,
                first_audio_ms=first_audio_ms,
            ) from exc
        finally:
            if on_tts_rms is not None:
                on_tts_rms(0.0)
            if on_level is not None:
                on_level(0.0)
        return first_audio_ms if first_audio_ms is not None else (time.perf_counter() - t0) * 1000.0

    def _play_unary_fallback(
        self,
        text: str,
        t0: float,
        on_level: Callable[[float], None] | None = None,
        *,
        cancel_event: threading.Event | None = None,
        on_tts_rms: Callable[[float], None] | None = None,
    ) -> float:
        response = self._client.synthesize_speech(
            input=texttospeech.SynthesisInput(text=text),
            voice=texttospeech.VoiceSelectionParams(
                language_code=self.language_code,
                name=self.voice_name,
            ),
            audio_config=texttospeech.AudioConfig(
                audio_encoding=texttospeech.AudioEncoding.LINEAR16,
                sample_rate_hertz=CHIRP_SAMPLE_RATE_HZ,
            ),
            timeout=getattr(self, "timeout_s", DEFAULT_TTS_TIMEOUT_S),
        )
        pcm_bytes = response.audio_content
        # Strip 44-byte RIFF/WAV header if present in LINEAR16 response
        if pcm_bytes.startswith(b"RIFF") and len(pcm_bytes) > 44:
            pcm_bytes = pcm_bytes[44:]
        first_audio_ms = (time.perf_counter() - t0) * 1000.0
        import sounddevice as sd

        try:
            with sd.RawOutputStream(
                samplerate=CHIRP_SAMPLE_RATE_HZ,
                channels=1,
                dtype="int16",
            ) as out_stream:
                chunk_bytes = 2400  # 50ms @ 24kHz int16
                for i in range(0, len(pcm_bytes), chunk_bytes):
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    slice_bytes = pcm_bytes[i : i + chunk_bytes]
                    if on_level is not None or on_tts_rms is not None:
                        samples = np.frombuffer(slice_bytes, dtype=np.int16)
                        if samples.size > 0:
                            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
                            norm_lvl = min(1.0, rms / 5000.0)
                            if on_level is not None:
                                on_level(norm_lvl)
                            if on_tts_rms is not None:
                                on_tts_rms(norm_lvl)
                    out_stream.write(slice_bytes)
        finally:
            if on_tts_rms is not None:
                on_tts_rms(0.0)
            if on_level is not None:
                on_level(0.0)
        return first_audio_ms

    def speak(
        self,
        text: str | Iterable[str],
        *,
        interaction_id: int | None = None,
        mic_stream: SingleAudioStream | None = None,
        on_level: Callable[[float], None] | None = None,
        cancel_event: threading.Event | None = None,
        barge_in_factory: Callable[[threading.Event, Callable[[], float]], Any] | None = None,
    ) -> TTSResult:
        """Synthesize `text` via Chirp 3: HD, play over default speakers, and log cost_ledger.

        `text` may also be sentences that are still arriving; the first is spoken at once.
        """
        spoken = text.strip() if isinstance(text, str) else _SpokenSentences(text)
        chars_before = self.repository.get_monthly_tts_chars()
        if not spoken:
            return TTSResult(
                voice_name=self.voice_name,
                chars_used=0,
                monthly_chars_used=chars_before,
                free_tier_remaining=max(0, self.free_tier_limit - chars_before),
                cost_usd=0.0,
                cost_inr=0.0,
                first_audio_ms=0.0,
                latency_ms=0.0,
                interrupted=False,
            )

        total_chars_logged = 0
        total_cost_usd = 0.0
        total_cost_inr = 0.0

        def _charge(chars: int) -> None:
            """Log one synthesis attempt, including failed ones that may still be billed."""
            nonlocal total_chars_logged, total_cost_usd, total_cost_inr
            cost_usd, cost_inr = self.repository.calculate_tts_cost(
                tts_chars=chars,
                monthly_chars_used_before=chars_before + total_chars_logged,
                fx_rate_inr=self.fx_rate_inr,
                free_tier_limit=self.free_tier_limit,
            )
            self.repository.log_cost(
                service="cloud_tts",
                model_or_voice=self.voice_name,
                interaction_id=interaction_id,
                tts_chars=chars,
                cost_usd=cost_usd,
                cost_inr=cost_inr,
                fx_rate_inr=self.fx_rate_inr,
            )
            total_chars_logged += chars
            total_cost_usd += cost_usd
            total_cost_inr += cost_inr

        def _chars_sent() -> int:
            return len(spoken) if isinstance(spoken, str) else sum(map(len, spoken.sent))

        active_cancel = cancel_event if cancel_event is not None else threading.Event()
        current_tts_level = [0.0]

        def _set_tts_rms(level: float) -> None:
            current_tts_level[0] = level

        def _get_tts_rms() -> float:
            return current_tts_level[0]

        monitor_cm: Any = (
            barge_in_factory(active_cancel, _get_tts_rms)
            if (barge_in_factory is not None and mic_stream is not None)
            else contextlib.nullcontext()
        )
        if mic_stream is not None and barge_in_factory is None:
            mic_stream.mute_input()

        streaming_options: dict[str, Any] = {}
        if barge_in_factory is not None or cancel_event is not None:
            streaming_options["cancel_event"] = active_cancel
        unary_options = dict(streaming_options)
        if barge_in_factory is not None:
            streaming_options["on_tts_rms"] = _set_tts_rms
        if unary_options:
            unary_options["on_tts_rms"] = _set_tts_rms

        t0 = time.perf_counter()
        try:
            with monitor_cm:
                try:
                    first_audio_ms = self._play_streaming(
                        spoken, t0, on_level=on_level, **streaming_options
                    )
                    _charge(_chars_sent())
                except Exception as exc:
                    # Always log the streaming attempt before deciding on fallback so cost_ledger
                    # never under-reports potentially billed attempts.
                    _charge(_chars_sent())
                    interrupted_stream = isinstance(exc, _StreamInterruptedError)
                    original = exc.original if interrupted_stream else exc
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    if active_cancel.is_set() or (interrupted_stream and exc.emitted_audio):
                        logger.warning(
                            "Chirp 3 streaming_synthesize failed after audio started (%s); "
                            "skipping unary fallback to avoid double playback",
                            original,
                        )
                        first_audio_ms = (
                            exc.first_audio_ms if interrupted_stream else None
                        ) or elapsed_ms
                    else:
                        timeout_message = (
                            "Text-to-Speech request timed out after "
                            f"{getattr(self, 'timeout_s', DEFAULT_TTS_TIMEOUT_S):.0f}s."
                        )
                        if _is_timeout_error(original):
                            raise TimeoutError(timeout_message) from original
                        logger.warning(
                            "Chirp 3 streaming_synthesize failed before first audio byte (%s); "
                            "falling back to synthesize_speech",
                            original,
                        )
                        whole = spoken if isinstance(spoken, str) else spoken.everything()
                        try:
                            first_audio_ms = self._play_unary_fallback(
                                whole, t0, on_level=on_level, **unary_options
                            )
                        except Exception as fb_exc:
                            if _is_timeout_error(fb_exc):
                                raise TimeoutError(timeout_message) from fb_exc
                            raise
                        _charge(len(whole))
        finally:
            if mic_stream is not None:
                # Allow Bluetooth/speaker room tail to decay before re-enabling mic capture
                time.sleep(0.25)
                mic_stream.unmute_input()

        latency_ms = (time.perf_counter() - t0) * 1000.0
        monthly_chars_used = chars_before + total_chars_logged
        free_tier_remaining = max(0, self.free_tier_limit - monthly_chars_used)
        return TTSResult(
            voice_name=self.voice_name,
            chars_used=total_chars_logged,
            monthly_chars_used=monthly_chars_used,
            free_tier_remaining=free_tier_remaining,
            cost_usd=round(total_cost_usd, 8),
            cost_inr=round(total_cost_inr, 6),
            first_audio_ms=first_audio_ms,
            latency_ms=latency_ms,
            interrupted=active_cancel.is_set(),
        )
