"""Watch Mode: looks at one window now and then, until it shows what the user is waiting for."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from backend.system_tools.screen import encode_png, is_locked, scaled_size
from backend.system_tools.window_picture import Window, check_window, window_pixels

logger = logging.getLogger(__name__)

WATCH_MINUTES = 30
CHECK_EVERY_S = 5.0
SEND_EVERY_S = 30.0
MAX_FAILURES = 3
_PIXEL_CHANGED = 24  # Difference in brightness, out of 255
_PIXELS_CHANGED = 6
_REMEMBERED = 3  # A blinking cursor keeps returning to a picture that was already sent

_PAUSED = {
    "other_page": "I've paused, sir. That page isn't showing any more. I'll go on when it's back.",
    "hidden": "I've paused, sir. I can't see that window. Leave a strip of it showing, and I'll go on.",
    "blank": "I've paused, sir. I can't get a picture of that window.",
}


@dataclass(frozen=True)
class WatchAnswer:
    seen: bool
    text: str  # What to say when it was seen, otherwise a note about what is there now


# Gets the user's request, the picture as PNG and the note from the first look
LookFor = Callable[[str, bytes, str], WatchAnswer]


@dataclass
class _Watch:
    window: Window
    what: str
    request: str
    ends_at: float
    note: str = field(default="", repr=False)
    sent: deque[np.ndarray] = field(default_factory=lambda: deque(maxlen=_REMEMBERED), repr=False)
    next_look: float = 0.0
    failures: int = 0
    paused: str | None = None
    paused_checks: int = 0
    told: set[str] = field(default_factory=set)  # Pauses that were already mentioned
    over: threading.Event = field(default_factory=threading.Event)


def is_different(a: np.ndarray, b: np.ndarray) -> bool:
    """Return True when more than a few pixels differ clearly, such as one digit in small text."""
    if a.shape != b.shape:
        return True
    difference = np.maximum(a, b) - np.minimum(a, b)
    return int(np.count_nonzero(difference > _PIXEL_CHANGED)) >= _PIXELS_CHANGED


def _shrink(pixels: np.ndarray) -> np.ndarray:
    """Bring a large window down to the size that is sent, averaging so that text stays readable."""
    height, width, _ = pixels.shape
    new_width, new_height = scaled_size(width, height)
    if (new_width, new_height) == (width, height):
        return pixels
    rows = np.linspace(0, height, new_height + 1).astype(int)
    columns = np.linspace(0, width, new_width + 1).astype(int)
    total = np.add.reduceat(pixels.astype(np.uint32), rows[:-1], axis=0)
    total = np.add.reduceat(total, columns[:-1], axis=1)
    area = np.diff(rows)[:, None, None] * np.diff(columns)[None, :, None]
    return (total // area).astype(np.uint8)


class ScreenWatch:
    """Watches one window at a time. What it has to say waits until Jarvis is on standby."""

    def __init__(
        self,
        look_for: LookFor,
        *,
        pictures_left: Callable[[], int],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.pictures_left = pictures_left
        self.on_change: Callable[[bool], None] = lambda _watching: None  # For the HUD
        self._look_for = look_for
        self._clock = clock
        self._lock = threading.Lock()
        self._current: _Watch | None = None
        self._result: str | None = None  # How a watch ended
        self._notice: str | None = None  # Why the current one is paused

    def start(self, window: Window, what: str, request: str) -> None:
        """Watch a window in the background, instead of any earlier one."""
        watch = _Watch(window, what, request, self._clock() + WATCH_MINUTES * 60)
        self._replace(watch)
        threading.Thread(target=self._run, args=(watch,), name="jarvis-watch", daemon=True).start()

    def stop(self) -> bool:
        """Stop, but keep an earlier result. Returns False if nothing was being watched."""
        return self._replace(None)

    def _replace(self, watch: _Watch | None) -> bool:
        with self._lock:
            earlier, self._current, self._notice = self._current, watch, None
            if earlier is not None:
                earlier.over.set()
            # Told while locked, or a watch that ends now could switch off the sign of a new one
            if watch is not None or earlier is not None:
                self.on_change(watch is not None)
        return earlier is not None

    @property
    def is_running(self) -> bool:
        return self._current is not None

    def describe(self) -> str | None:
        """Return what is being watched, or None."""
        watch = self._current
        if watch is None:
            return None
        minutes = max(1, round((watch.ends_at - self._clock()) / 60))
        left = f"{minutes} minute{'s' if minutes != 1 else ''} left"
        doing = "I've paused, but I'm waiting" if watch.paused else "I'm watching"
        return f"{doing} for '{watch.what}', sir, with {left}."

    def poll(self) -> bool:
        """Return True when there is something to say."""
        return self._result is not None or self._notice is not None

    def take(self) -> str | None:
        with self._lock:
            if self._result is None:
                notice, self._notice = self._notice, None
                return notice
            result, self._result = self._result, None
        return result

    def take_result(self) -> str | None:
        """Return how a watch ended, if that was not said yet."""
        with self._lock:
            result, self._result = self._result, None
        return result

    def _run(self, watch: _Watch) -> None:
        while not watch.over.is_set():
            try:
                self.check(watch)
            except Exception as exc:
                logger.warning("Could not check the watched window: %s", type(exc).__name__)
                self._failed(watch)
            watch.over.wait(CHECK_EVERY_S)

    def check(self, watch: _Watch) -> None:
        """Look at the window once, and ask the model only if it changed."""
        now = self._clock()
        if now >= watch.ends_at:
            unseen = " I couldn't see it at the end." if watch.paused else ""
            self._finish(
                watch, f"I've stopped watching, sir. {WATCH_MINUTES} minutes are up, and I didn't "
                f"see what you asked for.{unseen}",
            )
            return
        if is_locked():
            watch.paused = "locked"
            return
        state = check_window(watch.window)
        if state == "closed":
            self._finish(watch, "That window was closed, sir, so I've stopped watching.")
            return
        pixels = window_pixels(watch.window) if state == "ok" else None
        if pixels is None:
            self._pause(watch, "blank" if state == "ok" else state)
            return
        if check_window(watch.window) != "ok" or is_locked():
            return  # It changed while the picture was taken, which may show something else
        if watch.paused is not None:
            self._go_on(watch)
        if now < watch.next_look:
            return
        gray = pixels.mean(axis=2, dtype=np.float32).astype(np.uint8)
        if not all(is_different(gray, earlier) for earlier in watch.sent):
            return
        if self.pictures_left() <= 0:
            self._finish(watch, "I've stopped watching, sir. Today's limit for pictures is used up.")
            return
        png = encode_png(_shrink(pixels))
        if watch.over.is_set():  # Last, because preparing the picture takes a moment
            return
        watch.next_look = now + SEND_EVERY_S
        answer = self._look_for(watch.request, png, watch.note)
        watch.failures = 0
        watch.sent.append(gray)  # Only now, so that a failed request is tried again
        if answer.seen:
            self._finish(watch, answer.text)
        elif not watch.note:
            watch.note = answer.text

    def _pause(self, watch: _Watch, reason: str) -> None:
        """Send nothing. Say so once, and only if it lasts, not for a quick look at another tab."""
        watch.paused_checks = watch.paused_checks + 1 if watch.paused == reason else 1
        watch.paused = reason
        if watch.paused_checks >= 2 and reason not in watch.told:
            watch.told.add(reason)
            with self._lock:
                if self._current is watch:
                    self._notice = _PAUSED[reason]

    def _go_on(self, watch: _Watch) -> None:
        watch.paused, watch.paused_checks = None, 0
        with self._lock:
            if self._current is watch:
                self._notice = None  # It is no longer true

    def _failed(self, watch: _Watch) -> None:
        watch.failures += 1
        if watch.failures >= MAX_FAILURES:
            self._finish(watch, "I've stopped watching, sir. Something kept going wrong.")

    def _finish(self, watch: _Watch, message: str) -> None:
        """End the watch, unless the user stopped it in the meantime."""
        with self._lock:
            if self._current is not watch:
                return
            self._current, self._result, self._notice = None, message, None
            watch.over.set()
            self.on_change(False)
