"""Takes one picture of the screen or active window, in memory only."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import sys
import zlib
from typing import Literal

import numpy as np

ScreenArea = Literal["window", "screen"]

MAX_SIDE = 1600  # Small text stays readable; the model charges the same up to this size
MIN_WINDOW_SIDE = 120  # Anything smaller is not a window the user is reading
_PER_MONITOR_AWARE = ctypes.c_void_p(-4)
_FRAME_BOUNDS = 9  # DWMWA_EXTENDED_FRAME_BOUNDS, which leaves out the invisible border
_MONITOR_NEAREST = 2
_SRCCOPY = 0x00CC0020
_HALFTONE = 4


def scaled_size(width: int, height: int, limit: int = MAX_SIDE) -> tuple[int, int]:
    """Shrink to fit `limit` on the longest side; never enlarge."""
    scale = min(1.0, limit / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def encode_png(rgb: np.ndarray) -> bytes:
    """Encode a (height, width, 3) picture as PNG."""
    height, width, _ = rgb.shape
    # Store each row as its difference from the row above, which compresses screens well
    above = np.vstack([np.zeros((1, width, 3), np.uint8), rgb[:-1]])
    rows = np.full((height, 1 + width * 3), 2, dtype=np.uint8)
    rows[:, 1:] = (rgb - above).reshape(height, -1)

    def _chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows.tobytes(), 6))
        + _chunk(b"IEND", b"")
    )


def capture_png(area: ScreenArea) -> bytes:
    """Return a PNG of the active window, or of the monitor it is on."""
    if sys.platform != "win32":
        raise OSError("Screen capture only works on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_awareness = user32.SetThreadDpiAwarenessContext
    set_awareness.argtypes, set_awareness.restype = [ctypes.c_void_p], ctypes.c_void_p
    before = set_awareness(_PER_MONITOR_AWARE)  # Real pixels, whatever the display scaling
    try:
        return encode_png(_copy_pixels(user32, _find_area(user32, area)))
    finally:
        if before:
            set_awareness(before)


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("monitor", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)
    ]


def _find_area(user32: ctypes.WinDLL, area: ScreenArea) -> wt.RECT:
    user32.GetForegroundWindow.restype = wt.HWND
    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.MonitorFromWindow.restype = wt.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MonitorInfo)]

    window = user32.GetForegroundWindow()
    info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
    monitor = user32.MonitorFromWindow(window, _MONITOR_NEAREST)
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if area == "screen" or not window:
        return info.monitor

    rect = wt.RECT()
    bounds = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute
    bounds.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    if bounds(window, _FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        return info.monitor
    # Keep to the part on the monitor; a maximized window reaches slightly past it
    rect.left, rect.top = max(rect.left, info.monitor.left), max(rect.top, info.monitor.top)
    rect.right = min(rect.right, info.monitor.right)
    rect.bottom = min(rect.bottom, info.monitor.bottom)
    too_small = min(rect.right - rect.left, rect.bottom - rect.top) < MIN_WINDOW_SIDE
    return info.monitor if too_small else rect


def _copy_pixels(user32: ctypes.WinDLL, rect: wt.RECT) -> np.ndarray:
    """Copy part of the screen, shrunk to the size that is sent."""
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32.GetDC.argtypes, user32.GetDC.restype = [wt.HWND], wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [wt.HDC], wt.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [wt.HDC, wt.HGDIOBJ], wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
    gdi32.StretchBlt.argtypes = [
        wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD,
    ]
    gdi32.GetDIBits.argtypes = [
        wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT
    ]

    source_width, source_height = rect.right - rect.left, rect.bottom - rect.top
    width, height = scaled_size(source_width, source_height)
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    previous = gdi32.SelectObject(memory, bitmap)
    try:
        gdi32.SetStretchBltMode(memory, _HALFTONE)
        copied = gdi32.StretchBlt(
            memory, 0, 0, width, height,
            screen, rect.left, rect.top, source_width, source_height, _SRCCOPY,
        )
        if not copied:
            raise ctypes.WinError(ctypes.get_last_error())
        gdi32.SelectObject(memory, previous)
        # Top-down rows of blue, green, red, unused
        header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = np.empty((height, width, 4), dtype=np.uint8)
        if not gdi32.GetDIBits(
            memory, bitmap, 0, height, pixels.ctypes.data, ctypes.create_string_buffer(header, 44), 0
        ):
            raise OSError("Windows did not return the picture.")
        return pixels[:, :, 2::-1].copy()
    finally:
        gdi32.SelectObject(memory, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)
