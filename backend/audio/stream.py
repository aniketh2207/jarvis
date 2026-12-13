"""Single-stream 16 kHz mono PCM audio input and ring buffer for Jarvis v1."""

from __future__ import annotations

import queue
import threading
from collections import deque
from typing import Deque

import numpy as np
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

        pre_roll_capacity = max(frame_samples, int(sample_rate * pre_roll_seconds))
        self._ring: Deque[int] = deque(maxlen=pre_roll_capacity)
        self._ring_lock = threading.Lock()
        self._frame_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=300)
        self._stream: sd.InputStream | None = None
        self._muted = False
        self.overflow_count = 0
        self.dropped_frames = 0

    def _callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        if status:
            self.overflow_count += 1
        if self._muted:
            return

        pcm = np.asarray(indata[:, 0], dtype=np.int16).copy()
        with self._ring_lock:
            self._ring.extend(pcm.tolist())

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

    def __enter__(self) -> SingleAudioStream:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()

    def mute_input(self) -> None:
        """Temporarily discard mic input (e.g. during chime/TTS playback) without closing stream."""
        self._muted = True
        self.clear_buffers()

    def unmute_input(self) -> None:
        """Resume buffering mic input cleanly after playback completes."""
        self.clear_buffers()
        self._muted = False

    def clear_buffers(self) -> None:
        """Discard any buffered raw PCM frames from RAM immediately."""
        with self._ring_lock:
            self._ring.clear()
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
            if not self._ring:
                return np.empty(0, dtype=np.int16)
            return np.asarray(self._ring, dtype=np.int16)
