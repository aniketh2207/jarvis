"""Single-stream 16 kHz mono PCM audio input and ring buffer for Jarvis v1."""

from __future__ import annotations

import queue
import threading
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    import sounddevice as sd


class SingleAudioStream:
    """Manages one shared 16 kHz mono int16 microphone stream and pre-roll ring buffer.

    Keeping a single InputStream open across wake-word detection and STT capture avoids
    Windows WASAPI device re-open lockups across consecutive triggers.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        frame_samples: int = 512,
        pre_roll_seconds: float = 0.8,
        device: int | str | None = None,
    ) -> None:
        if channels != 1:
            raise ValueError("SingleAudioStream requires mono (channels=1)")
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_samples = frame_samples
        self.device = device

        self._ring_capacity = max(frame_samples, int(sample_rate * pre_roll_seconds))
        self._ring = np.zeros(self._ring_capacity, dtype=np.int16)
        self._ring_pos = 0
        self._ring_filled = 0
        self._ring_lock = threading.Lock()
        self._frame_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=300)
        self._stream: Any = None
        self._muted = False
        self._wake_only = False
        self.overflow_count = 0
        self.dropped_frames = 0

    @property
    def wake_only_mode(self) -> bool:
        """True while only wake-word frames are queued (pre-roll ring buffer stays empty)."""
        return self._wake_only

    def _callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: Any,
    ) -> None:
        if status:
            self.overflow_count += 1
        if self._muted:
            return

        pcm = np.asarray(indata[:, 0], dtype=np.int16).copy()
        n = int(pcm.shape[0])
        if n > 0 and not self._wake_only:
            with self._ring_lock:
                cap = self._ring_capacity
                if n >= cap:
                    self._ring[:] = pcm[-cap:]
                    self._ring_pos = 0
                    self._ring_filled = cap
                else:
                    end = self._ring_pos + n
                    if end <= cap:
                        self._ring[self._ring_pos : end] = pcm
                    else:
                        first = cap - self._ring_pos
                        self._ring[self._ring_pos : cap] = pcm[:first]
                        self._ring[0 : n - first] = pcm[first:]
                    self._ring_pos = end % cap
                    self._ring_filled = min(cap, self._ring_filled + n)

        try:
            self._frame_queue.put_nowait(pcm)
        except queue.Full:
            # Drop oldest frame so PortAudio callback never blocks
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._frame_queue.put_nowait(pcm)
            except queue.Full:
                pass
            self.dropped_frames += 1

    def start(self) -> None:
        """Open and start the single 16 kHz mono microphone input stream."""
        if self._stream is not None:
            return
        import sounddevice as sd

        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="int16",
            blocksize=self.frame_samples,
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        """Stop and close the microphone stream and clear buffers."""
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        self.clear_buffers()

    def reopen(self) -> None:
        """Close and reopen the single microphone input stream cleanly."""
        self.stop()
        self._muted = False
        self.start()

    def __enter__(self) -> SingleAudioStream:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()

    def mute_input(self) -> None:
        """Temporarily discard mic input (e.g. during chime/TTS playback) without closing stream."""
        self._wake_only = False
        self._muted = True
        self.clear_buffers()

    def unmute_input(self) -> None:
        """Resume buffering mic input cleanly after playback completes."""
        self._wake_only = False
        self.clear_buffers()
        self._muted = False

    def enable_wake_only(self) -> None:
        """Queue frames solely for barge-in wake-word detection without filling the STT ring buffer."""
        self.clear_buffers()
        self._wake_only = True
        self._muted = False

    def disable_wake_only(self, *, keep_muted: bool = True) -> None:
        """Leave wake-only mode and discard any queued speaker-bleed frames."""
        self._wake_only = False
        self._muted = keep_muted
        self.clear_buffers()

    def clear_buffers(self) -> None:
        """Discard any buffered raw PCM frames from RAM immediately."""
        with self._ring_lock:
            self._ring.fill(0)
            self._ring_pos = 0
            self._ring_filled = 0
        while True:
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                break

    def read_frame(self, timeout: float = 0.5) -> np.ndarray | None:
        """Read the next int16 PCM frame from the queue, or None on timeout."""
        try:
            return self._frame_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def snapshot_ring(self) -> np.ndarray:
        """Return a copy of the pre-roll ring buffer as a 1D int16 numpy array."""
        with self._ring_lock:
            if self._ring_filled == 0:
                return np.empty(0, dtype=np.int16)
            if self._ring_filled < self._ring_capacity:
                return self._ring[: self._ring_filled].copy()
            return np.concatenate((self._ring[self._ring_pos :], self._ring[: self._ring_pos]))
