"""Remove what the speakers are playing from the microphone, so "Hey Jarvis" is heard over media.

Windows provides a copy of the speaker output ("loopback"). An adaptive filter learns how that
sound reaches the microphone through the room, and subtracts it. All audio stays in memory.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import POINTER, c_byte, c_int16, c_uint32, c_uint64, cast
from typing import Any, Protocol

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK = 512  # 32 ms, the microphone's frame size
PARTITIONS = 16  # The filter covers 512 ms: audio buffering plus the room's echo
STEP_SIZE = 0.5
MIN_STEP = 0.15
SILENCE_RMS = 2.0
ENERGY_MEMORY = 0.99  # Averages over about 3 seconds
REMOVING_RATIO = 1.5
KEEP_SECONDS = 4
ARRIVAL_SECONDS = 0.025  # Speaker sound reaches us in 10 ms packets
REOPEN_SECONDS = 2.0

_SHARED_MODE = 0
_LOOPBACK = 0x00020000
_AUTO_CONVERT = 0x80000000 | 0x08000000
_BUFFER_100NS = 2_000_000
_TIMESTAMP_ERROR = 0x4


class Speaker(Protocol):
    def read(self, start: int, count: int) -> np.ndarray: ...


class SpeakerCapture:
    """Keeps the last few seconds of speaker output on the `time.perf_counter` clock."""

    def __init__(self) -> None:
        self._ring = np.zeros(KEEP_SECONDS * SAMPLE_RATE, dtype=np.float32)
        self._end = 0  # Sample number just after the newest one, counted from clock zero
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="jarvis-speaker-copy", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def write(self, samples: np.ndarray, start: int | None) -> None:
        """Store samples. A small timing wobble is ignored; a real gap was silence."""
        with self._lock:
            if start is None or abs(start - self._end) < SAMPLE_RATE // 100:
                start = self._end
            if start > self._end:
                gap = min(start - self._end, self._ring.size)
                self._ring[np.arange(start - gap, start) % self._ring.size] = 0.0
            self._ring[np.arange(start, start + samples.size) % self._ring.size] = samples
            self._end = start + samples.size

    def read(self, start: int, count: int) -> np.ndarray:
        """Return the samples from `start`, with zeros where nothing was playing."""
        wanted = np.arange(start, start + count)
        with self._lock:
            known = (wanted < self._end) & (wanted >= self._end - self._ring.size)
            return np.where(known, self._ring[wanted % self._ring.size], 0.0)

    def _run(self) -> None:
        from backend.system_tools.volume import _com_scope

        reported = False
        with _com_scope():
            while not self._stop.is_set():
                try:
                    self._capture_default_speaker()
                    reported = False
                except Exception as exc:  # For example, the speaker was unplugged
                    if not reported:
                        logger.warning("Echo cancelling is paused: %r", exc)
                    reported = True
                    self._stop.wait(REOPEN_SECONDS)

    def _capture_default_speaker(self) -> None:
        """Copy the default speaker's output until it changes or Jarvis stops."""
        from pycaw.pycaw import AudioUtilities

        speaker = AudioUtilities.GetSpeakers()
        client, capture = _open_loopback(speaker)
        client.Start()
        try:
            check_at = time.monotonic() + REOPEN_SECONDS
            while not self._stop.wait(0.005):
                while capture.GetNextPacketSize():
                    data, count, flags, _position, clock_100ns = capture.GetBuffer()
                    samples = np.ctypeslib.as_array(cast(data, POINTER(c_int16)), (count,))
                    start = None
                    if not flags & _TIMESTAMP_ERROR:
                        start = clock_100ns * SAMPLE_RATE // 10_000_000
                    self.write(samples.astype(np.float32), start)
                    capture.ReleaseBuffer(count)
                if time.monotonic() >= check_at:
                    check_at = time.monotonic() + REOPEN_SECONDS
                    if AudioUtilities.GetSpeakers().id != speaker.id:
                        return
        finally:
            client.Stop()


def _open_loopback(speaker: Any) -> tuple[Any, Any]:
    """Open a copy of a speaker's output, converted by Windows to 16 kHz mono."""
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
    from pycaw.api.audioclient.depend import WAVEFORMATEX
    from pycaw.pycaw import IAudioClient

    class IAudioCaptureClient(IUnknown):
        _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
        _methods_ = (
            COMMETHOD(
                [], HRESULT, "GetBuffer",
                (["out"], POINTER(POINTER(c_byte)), "data"),
                (["out"], POINTER(c_uint32), "count"),
                (["out"], POINTER(c_uint32), "flags"),
                (["out"], POINTER(c_uint64), "position"),
                (["out"], POINTER(c_uint64), "clock"),
            ),
            COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "count")),
            COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "count")),
        )  # fmt: skip

    wave_format = WAVEFORMATEX()
    wave_format.wFormatTag = 1  # PCM
    wave_format.nChannels = 1
    wave_format.nSamplesPerSec = SAMPLE_RATE
    wave_format.wBitsPerSample = 16
    wave_format.nBlockAlign = 2
    wave_format.nAvgBytesPerSec = SAMPLE_RATE * 2

    client = cast(
        speaker._dev.Activate(IAudioClient._iid_, CLSCTX_ALL, None), POINTER(IAudioClient)
    )
    client.Initialize(
        _SHARED_MODE, _LOOPBACK | _AUTO_CONVERT, _BUFFER_100NS, 0, ctypes.pointer(wave_format), None
    )
    capture = cast(client.GetService(IAudioCaptureClient._iid_), POINTER(IAudioCaptureClient))
    return client, capture


class EchoCanceller:
    """A frequency-domain adaptive filter that subtracts the speaker sound from the mic."""

    def __init__(self, speaker: Speaker) -> None:
        self._speaker = speaker
        bins = BLOCK + 1
        self._filter = np.zeros((PARTITIONS, bins), dtype=np.complex128)
        self._spectra = np.zeros((PARTITIONS, bins), dtype=np.complex128)
        self._power = np.zeros(bins)
        self._previous = np.zeros(BLOCK)
        self._next_start: int | None = None
        self._mic_energy = 0.0
        self._cleaned_energy = 0.0

    @property
    def is_removing(self) -> bool:
        """True while a good part of what the mic hears is speaker sound being removed."""
        return self._mic_energy > REMOVING_RATIO * self._cleaned_energy

    def process(self, frame: np.ndarray, start: int) -> np.ndarray:
        """Return one mic frame without the speaker sound. `start` is its place on the clock."""
        cleaned = self._clean(frame, start) if frame.size == BLOCK else frame
        self._mic_energy = ENERGY_MEMORY * self._mic_energy + _rms(frame) ** 2
        self._cleaned_energy = ENERGY_MEMORY * self._cleaned_energy + _rms(cleaned) ** 2
        return cleaned

    def _clean(self, frame: np.ndarray, start: int) -> np.ndarray:
        ready_in = (start + BLOCK) / SAMPLE_RATE + ARRIVAL_SECONDS - time.perf_counter()
        if 0 < ready_in < 0.1:
            time.sleep(ready_in)

        if self._next_start is None or abs(start - self._next_start) >= BLOCK:
            self._load_history(start)  # Frames were skipped, for example while Jarvis spoke
        self._next_start = start + BLOCK
        self._push(self._speaker.read(start, BLOCK))

        spectra = self._spectra
        self._power = 0.8 * self._power + 0.2 * np.sum(np.abs(spectra) ** 2, axis=0)
        if not np.any(np.abs(spectra[:, 1:]) > SILENCE_RMS * BLOCK):
            return frame

        mic = frame.astype(np.float64)
        echo = np.fft.irfft(np.sum(self._filter * spectra, axis=0))[BLOCK:]
        cleaned = mic - echo
        mic_rms, echo_rms, cleaned_rms = _rms(mic), _rms(echo), _rms(cleaned)
        if cleaned_rms > 2.0 * mic_rms + SILENCE_RMS:  # The filter no longer fits the room
            self._filter[:] = 0.0
            return frame

        # Learn slowly while something other than the speakers, such as the user, is loud
        step = STEP_SIZE * min(1.0, MIN_STEP + (echo_rms / (cleaned_rms + 1.0)) ** 2)
        error = np.fft.rfft(np.concatenate((np.zeros(BLOCK), cleaned)))
        change = np.fft.irfft(step * np.conj(spectra) * error / (self._power + 1e4), axis=1)
        change[:, BLOCK:] = 0.0
        self._filter += np.fft.rfft(change, axis=1)
        if cleaned_rms >= mic_rms:  # Nothing to remove, for example with headphones
            return frame
        return np.clip(cleaned, -32767, 32767).astype(np.int16)

    def _push(self, block: np.ndarray) -> None:
        self._spectra = np.roll(self._spectra, 1, axis=0)
        self._spectra[0] = np.fft.rfft(np.concatenate((self._previous, block)))
        self._previous = block

    def _load_history(self, start: int) -> None:
        first = start - (PARTITIONS + 1) * BLOCK
        self._previous = self._speaker.read(first, BLOCK)
        for index in range(1, PARTITIONS + 1):
            self._push(self._speaker.read(first + index * BLOCK, BLOCK))


def _rms(signal: np.ndarray) -> float:
    return float(np.sqrt(np.mean(signal.astype(np.float64) ** 2)))
