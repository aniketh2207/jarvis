"""Takes pictures of one chosen window, also while other windows are partly in front of it."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

import numpy as np
import psutil

from backend.system_tools.apps import ALLOWED_APPS
from backend.system_tools.screen import MIN_WINDOW_SIDE, load_gdi32, read_bitmap

WindowState = Literal["ok", "closed", "hidden", "other_page"]
Box = tuple[int, int, int, int]  # Left, top, right, bottom

# Browsers, and apps built like them, stop drawing while nothing of their window can be seen
_STOPS_DRAWING = re.compile(r"Chrome_WidgetWin_\d+|MozillaWindowClass")
_NOT_A_WINDOW = frozenset({"Progman", "WorkerW", "Shell_TrayWnd"})  # The desktop and taskbar
_OWN_WINDOW = "jarvis-hud.exe"
_APP_NAMES = {
    process.lower(): spec.display_name
    for spec in ALLOWED_APPS.values()
    for process in spec.process_names
}
_SMALLEST_STRIP = 4  # Pixels
_FLAT = 2.0  # A picture with less contrast than this shows nothing
_PER_MONITOR_AWARE = ctypes.c_void_p(-4)
_FRAME_BOUNDS, _CLOAKED = 9, 14  # DWMWA_EXTENDED_FRAME_BOUNDS and DWMWA_CLOAKED
_EX_STYLE = -20
_SEE_THROUGH = 0x20 | 0x80 | 0x80000  # WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED
_RENDER_FULL_CONTENT = 2


@dataclass(frozen=True)
class Window:
    handle: int
    pid: int
    title: str
    app: str  # "Chrome", or "" when it has no useful name


def is_same_page(before: str, now: str) -> bool:
    """Compare window titles, ignoring changes such as "45%" to "46%" or "(2) Inbox".

    Other numbers count, because they may be all that tells two tabs apart.
    """
    return _title_words(before) == _title_words(now)


def _title_words(title: str) -> list[str]:
    title = re.sub(r"^\W*\(\d+\+?\)|\d+(?:[.,]\d+)?\s?%", " ", title)
    return re.findall(r"\w+", title.lower())


def is_covered(window: Box, screens: list[Box], in_front: list[Box]) -> bool:
    """Return True when no part of a window can be seen."""
    visible = [part for screen in screens if (part := _overlap(window, screen))]
    for cover in in_front:
        visible = [piece for part in visible for piece in _cut_out(part, cover)]
    return not visible


def _overlap(a: Box, b: Box) -> Box | None:
    box = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return box if min(box[2] - box[0], box[3] - box[1]) >= _SMALLEST_STRIP else None


def _cut_out(box: Box, hole: Box) -> list[Box]:
    """Return what is left of `box` around `hole`."""
    left, top, right, bottom = box
    x0, y0 = max(left, min(right, hole[0])), max(top, min(bottom, hole[1]))
    x1, y1 = max(left, min(right, hole[2])), max(top, min(bottom, hole[3]))
    if x0 >= x1 or y0 >= y1:
        return [box]
    around = [(left, top, right, y0), (left, y1, right, bottom), (left, y0, x0, y1), (x1, y0, right, y1)]
    return [piece for part in around if (piece := _overlap(part, box))]


def active_window() -> Window | None:
    """Return the window the user is working in, or None on the desktop or Jarvis's own HUD."""
    with _user32() as user32:
        handle = user32.GetForegroundWindow()
        if not handle or _class_name(user32, handle) in _NOT_A_WINDOW:
            return None
        pid = _process_id(user32, handle)
        try:
            process = psutil.Process(pid).name().lower()
        except psutil.Error:
            process = ""
        if process == _OWN_WINDOW:
            return None
        return Window(handle, pid, _title(user32, handle), _APP_NAMES.get(process, ""))


def check_window(window: Window) -> WindowState:
    """Return whether the window is still there, can be seen and shows the same page."""
    with _user32() as user32:
        handle = window.handle
        if not user32.IsWindow(handle) or _process_id(user32, handle) != window.pid:
            return "closed"
        if not user32.IsWindowVisible(handle) or user32.IsIconic(handle) or _is_cloaked(handle):
            return "hidden"
        if not is_same_page(window.title, _title(user32, handle)):
            return "other_page"
        if _STOPS_DRAWING.fullmatch(_class_name(user32, handle)) and is_covered(
            _bounds(handle), _screens(user32), _in_front_of(user32, handle)
        ):
            return "hidden"
        return "ok"


def window_pixels(window: Window) -> np.ndarray | None:
    """Return the window's (height, width, 3) pixels, or None if the app shows nothing."""
    with _user32() as user32:
        handle = window.handle
        if user32.IsHungAppWindow(handle):  # It would keep us waiting
            return None
        rect = wt.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if min(width, height) < MIN_WINDOW_SIDE:
            return None
        gdi32 = load_gdi32()
        source = user32.GetWindowDC(handle)
        memory = gdi32.CreateCompatibleDC(source)
        bitmap = gdi32.CreateCompatibleBitmap(source, width, height)
        previous = gdi32.SelectObject(memory, bitmap)
        try:
            drawn = user32.PrintWindow(handle, memory, _RENDER_FULL_CONTENT)
            gdi32.SelectObject(memory, previous)
            pixels = read_bitmap(gdi32, memory, bitmap, width, height) if drawn else None
        finally:
            gdi32.SelectObject(memory, previous)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memory)
            user32.ReleaseDC(handle, source)
        return pixels if pixels is not None and pixels[::4, ::4].std() >= _FLAT else None


@contextmanager
def _user32() -> Iterator[ctypes.WinDLL]:
    """Load the window functions, and use real pixels whatever the display scaling."""
    if sys.platform != "win32":
        raise OSError("Watching a window only works on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wt.HWND
    for name in ("IsWindow", "IsWindowVisible", "IsIconic", "IsHungAppWindow", "GetWindowTextLengthW"):
        getattr(user32, name).argtypes = [wt.HWND]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetWindowDC.argtypes, user32.GetWindowDC.restype = [wt.HWND], wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    set_awareness = user32.SetThreadDpiAwarenessContext
    set_awareness.argtypes, set_awareness.restype = [ctypes.c_void_p], ctypes.c_void_p
    before = set_awareness(_PER_MONITOR_AWARE)
    try:
        yield user32
    finally:
        if before:
            set_awareness(before)


def _title(user32: ctypes.WinDLL, handle: int) -> str:
    text = ctypes.create_unicode_buffer(user32.GetWindowTextLengthW(handle) + 1)
    user32.GetWindowTextW(handle, text, len(text))
    return text.value


def _class_name(user32: ctypes.WinDLL, handle: int) -> str:
    text = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(handle, text, len(text))
    return text.value


def _process_id(user32: ctypes.WinDLL, handle: int) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    return pid.value


def _dwm(handle: int, attribute: int, value: ctypes._SimpleCData | ctypes.Structure) -> bool:
    read = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute
    read.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    return read(handle, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0


def _is_cloaked(handle: int) -> bool:
    """Return True for a window Windows keeps out of sight, such as one on another desktop."""
    cloaked = wt.DWORD()
    return _dwm(handle, _CLOAKED, cloaked) and cloaked.value != 0


def _bounds(handle: int) -> Box:
    rect = wt.RECT()
    _dwm(handle, _FRAME_BOUNDS, rect)
    return (rect.left, rect.top, rect.right, rect.bottom)


def _screens(user32: ctypes.WinDLL) -> list[Box]:
    boxes: list[Box] = []
    callback_type = ctypes.WINFUNCTYPE(
        wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM
    )

    @callback_type
    def _add(_monitor: int, _dc: int, rect: ctypes._Pointer[wt.RECT], _data: int) -> bool:
        box = rect.contents
        boxes.append((box.left, box.top, box.right, box.bottom))
        return True

    user32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, callback_type, wt.LPARAM]
    user32.EnumDisplayMonitors(None, None, _add, 0)
    return boxes


def _in_front_of(user32: ctypes.WinDLL, handle: int) -> list[Box]:
    """Return the solid windows above one; Windows lists them from front to back."""
    boxes: list[Box] = []
    callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    @callback_type
    def _add(other: int, _data: int) -> bool:
        if other == handle:
            return False
        if (
            user32.IsWindowVisible(other)
            and not user32.IsIconic(other)
            and not user32.GetWindowLongW(other, _EX_STYLE) & _SEE_THROUGH
            and not _is_cloaked(other)
        ):
            boxes.append(_bounds(other))
        return True

    user32.EnumWindows.argtypes = [callback_type, wt.LPARAM]
    user32.EnumWindows(_add, 0)
    return boxes
