"""The speakers' sound is removed from the mic (generated sound only, no real audio)."""

from __future__ import annotations

import numpy as np
import pytest

from backend.audio import stream as stream_mod
from backend.audio.echo_cancel import BLOCK, SAMPLE_RATE, EchoCanceller, SpeakerCapture
from backend.audio.stream import SingleAudioStream
from backend.audio.wake_word import CLEANED_SOUND_MIN_SCORE, WakeWordSession


class _Speaker:
    def __init__(self, sound: np.ndarray) -> None:
        self.sound = sound

    def read(self, start: int, count: int) -> np.ndarray:
        index = np.arange(start, start + count)
        inside = (index >= 0) & (index < self.sound.size)
        return np.where(inside, self.sound[np.clip(index, 0, self.sound.size - 1)], 0.0)


def _rms(signal: np.ndarray) -> float:
    return float(np.sqrt(np.mean(signal.astype(float) ** 2)))


def _clean(canceller: EchoCanceller, mic: np.ndarray) -> np.ndarray:
    frames = mic.astype(np.int16).reshape(-1, BLOCK)
    return np.concatenate([canceller.process(f, i * BLOCK) for i, f in enumerate(frames)])


SAMPLES = 16 * BLOCK * 31  # 16 seconds in whole blocks
RNG = np.random.default_rng(0)
MEDIA = RNG.normal(size=SAMPLES) * 2000


def _in_room(sound: np.ndarray, delay_ms: int) -> np.ndarray:
    delay = delay_ms * SAMPLE_RATE // 1000
    late = np.concatenate((np.zeros(delay), sound))[: sound.size]
    return 0.5 * late + 0.2 * np.roll(late, 300)


@pytest.mark.parametrize("delay_ms", [25, 250])  # Laptop speakers, Bluetooth
def test_media_is_removed_and_the_voice_is_kept(delay_ms: int) -> None:
    voice = np.zeros(SAMPLES)
    voice[-16000:] = 300 * np.sin(np.arange(16000) * 0.1)
    echo = _in_room(MEDIA, delay_ms)
    canceller = EchoCanceller(_Speaker(MEDIA))
    cleaned = _clean(canceller, echo + voice)
    assert canceller.is_removing
    before_voice = slice(-32000, -16000)
    assert _rms(cleaned[before_voice]) < 0.3 * _rms(echo[before_voice])
    assert _rms(cleaned[-16000:] - voice[-16000:]) < 0.5 * _rms(voice[-16000:])


def test_mic_is_untouched_when_nothing_plays_or_nothing_is_heard() -> None:
    mic = RNG.normal(size=BLOCK * 20) * 100
    silent = _clean(EchoCanceller(_Speaker(np.zeros(BLOCK * 20))), mic)
    assert np.array_equal(silent, mic.astype(np.int16))
    canceller = EchoCanceller(_Speaker(MEDIA))
    headphones = _clean(canceller, mic)
    assert _rms(headphones) <= _rms(mic)
    assert not canceller.is_removing


def test_a_moved_speaker_never_makes_it_louder_for_long() -> None:
    canceller = EchoCanceller(_Speaker(MEDIA))
    echo = _in_room(MEDIA, 25)
    middle = SAMPLES // BLOCK // 2 * BLOCK
    echo[middle:] = -2 * _in_room(MEDIA, 90)[middle:]
    cleaned = _clean(canceller, echo)
    assert _rms(cleaned[-16000:]) < 0.5 * _rms(echo[-16000:])


def test_speaker_copy_ignores_jitter_and_keeps_silence() -> None:
    speaker = SpeakerCapture()
    speaker.write(np.ones(160, dtype=np.float32), 1000)
    speaker.write(np.full(160, 2, dtype=np.float32), 1165)  # 5 samples late: still continuous
    speaker.write(np.full(160, 3, dtype=np.float32), 3000)
    heard = speaker.read(1000, 2200)
    assert list(heard[[0, 159, 160, 319, 320, 1999, 2000, 2159, 2160]]) == [1, 1, 2, 2, 0, 0, 3, 3, 0]
    assert not speaker.read(-500, 100).any()


def test_mic_clock_is_steady_and_follows_a_real_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(stream_mod.time, "perf_counter", lambda: now[0])
    stream = SingleAudioStream()
    frame = np.ones((BLOCK, 1), dtype=np.int16)

    def deliver(count: int) -> list[int]:
        starts = []
        for number in range(count):
            now[0] += BLOCK / SAMPLE_RATE
            late = 0.004 * (number % 2)
            now[0] += late
            stream._callback(frame, BLOCK, None, 0)
            now[0] -= late
            assert stream.read_frame() is not None
            starts.append(stream.last_frame_start)
        return starts

    assert set(np.diff(deliver(40))) == {BLOCK}
    now[0] += 0.2  # Windows lost 200 ms of sound
    after = deliver(80)
    assert abs(after[-1] + BLOCK - now[0] * SAMPLE_RATE) < 0.01 * SAMPLE_RATE


def test_wake_word_listens_to_the_cleaned_sound() -> None:
    session = WakeWordSession.__new__(WakeWordSession)
    session.stream = SingleAudioStream()
    session.noise_floor_rms = 40.0
    heard: list[np.ndarray] = []

    class _Detector:
        chunk_samples = BLOCK

        def reset(self) -> None: ...

        def process_chunk(self, chunk: np.ndarray) -> bool:
            heard.append(chunk)
            return True

    class _Canceller:
        is_removing = True

        def process(self, frame: np.ndarray, start: int) -> np.ndarray:
            assert start == session.stream.last_frame_start
            return frame * 0 + 7

    session.detector = _Detector()  # type: ignore[assignment]
    session.echo_canceller = _Canceller()  # type: ignore[assignment]
    session.stream._callback(np.ones((BLOCK, 1), dtype=np.int16), BLOCK, None, 0)
    assert session.wait_for_wake_word()
    assert set(heard[0]) == {7}
    assert session.detector.min_score == CLEANED_SOUND_MIN_SCORE
