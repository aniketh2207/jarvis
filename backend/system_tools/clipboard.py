"""Reads and replaces the text on the Windows clipboard, and spots text that must stay private."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import re
import sys
import time

_UNICODE_TEXT = 13
_MOVEABLE = 0x0002
# Password managers add one of these so that other programs leave the text alone
_KEEP_OUT_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")

_KNOWN_KEYS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_\w{20,}|"
    r"\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}|\bsk-[\w-]{16,}|\bAIza[\w-]{30,}|\bya29\.[\w-]{20,}|"
    r"\bxox[a-z]-[\w-]{10,}|\beyJ[\w-]{10,}\.[\w-]{10,}"
)
_LABELLED = re.compile(
    r"\b(?:password|passwd|passcode|pwd|pin|cvv|otp|secret|api[ _-]?key|access[ _-]?key|"
    r"private[ _-]?key|token)\b[\"']?\s*(?:is\s+|[:=]\s*)[\"']?(?=\S*(?:\d|[^\w\s.,;!?'\"]))\S{3,}",
    re.I,
)
_ORDINARY = re.compile(
    r"(?:https?|ftp)://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+|(?:[A-Za-z]:|~|\.{0,2})?(?:[\\/][\w .-]+)+[\\/]?"
)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


class PrivateClipboardError(Exception):
    """The program that copied the text asked others not to use it."""


def looks_secret(text: str, *, guess: bool = True) -> bool:
    """Return True when the text seems to hold a password, key or card number.

    `guess` also counts random-looking words, which error codes and file paths often are.
    """
    if _KNOWN_KEYS.search(text) or _LABELLED.search(text):
        return True
    if any(_passes_card_check(match.group()) for match in _CARD.finditer(text)):
        return True
    if not guess:
        return False
    words = [word.strip("\"'`,;()[]<>") for word in text.split()]
    alone = len(words) == 1
    return any(_looks_random(word, shortest=8 if alone else 20) for word in words)


def _passes_card_check(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", number)][::-1]
    doubled = [sum(divmod(digit * 2, 10)) for digit in digits[1::2]]
    return len(set(digits)) > 1 and (sum(digits[::2]) + sum(doubled)) % 10 == 0


def _looks_random(word: str, *, shortest: int) -> bool:
    """A word mixing three kinds of characters, or a very long run of letters and digits."""
    if len(word) < shortest or _ORDINARY.fullmatch(word):
        return False
    kinds = [
        any(c.islower() for c in word),
        any(c.isupper() for c in word),
        any(c.isdigit() for c in word),
        any(not c.isalnum() and c not in ".-_'" for c in word),
    ]
    if re.fullmatch(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9+/_=-]{32,}", word):
        return True
    return sum(kinds) >= 3 and kinds[2]


def _libraries() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    if sys.platform != "win32":
        raise OSError("The clipboard only works on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [wt.UINT], wt.HANDLE
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE
    user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
    user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [wt.UINT, ctypes.c_size_t], wt.HANDLE
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wt.HANDLE], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HANDLE]
    kernel32.GlobalFree.argtypes = [wt.HANDLE]
    return user32, kernel32


def _open(user32: ctypes.WinDLL) -> None:
    """Open the clipboard, waiting briefly if another program is using it."""
    for _attempt in range(10):
        if user32.OpenClipboard(None):
            return
        time.sleep(0.03)
    raise OSError("Another program is using the clipboard.")


def read_clipboard() -> str:
    """Return the text on the clipboard, or "" when it holds none."""
    user32, kernel32 = _libraries()
    _open(user32)
    try:
        for name in _KEEP_OUT_FORMATS:
            if user32.IsClipboardFormatAvailable(user32.RegisterClipboardFormatW(name)):
                raise PrivateClipboardError
        handle = user32.GetClipboardData(_UNICODE_TEXT)
        if not handle:
            return ""
        address = kernel32.GlobalLock(handle)
        if not address:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(address)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_version() -> int:
    """Return a number that changes whenever anything is copied."""
    return int(_libraries()[0].GetClipboardSequenceNumber())


def write_clipboard(text: str) -> None:
    """Replace what is on the clipboard with text."""
    user32, kernel32 = _libraries()
    data = ctypes.create_unicode_buffer(text.replace("\r\n", "\n").replace("\n", "\r\n"))
    size = ctypes.sizeof(data)
    handle = kernel32.GlobalAlloc(_MOVEABLE, size)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    handed_over = False
    try:
        ctypes.memmove(kernel32.GlobalLock(handle), data, size)
        kernel32.GlobalUnlock(handle)
        _open(user32)
        try:
            user32.EmptyClipboard()
            handed_over = bool(user32.SetClipboardData(_UNICODE_TEXT, handle))
            if not handed_over:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            user32.CloseClipboard()
    finally:
        if not handed_over:  # Windows owns it after a successful call
            kernel32.GlobalFree(handle)
