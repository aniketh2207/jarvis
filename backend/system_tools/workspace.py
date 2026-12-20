"""SQLite allowlisted workspace launcher using non-focus-stealing Win32 execution."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import shutil
import time
from pathlib import Path
from typing import Any

from backend.db.repository import JarvisRepository
from backend.system_tools.contracts import make_result

SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
STARTF_USESHOWWINDOW = 0x00000001
CREATE_NEW_CONSOLE = 0x00000010


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.wintypes.DWORD),
        ("lpReserved", ctypes.wintypes.LPWSTR),
        ("lpDesktop", ctypes.wintypes.LPWSTR),
        ("lpTitle", ctypes.wintypes.LPWSTR),
        ("dwX", ctypes.wintypes.DWORD),
        ("dwY", ctypes.wintypes.DWORD),
        ("dwXSize", ctypes.wintypes.DWORD),
        ("dwYSize", ctypes.wintypes.DWORD),
        ("dwXCountChars", ctypes.wintypes.DWORD),
        ("dwYCountChars", ctypes.wintypes.DWORD),
        ("dwFillAttribute", ctypes.wintypes.DWORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("wShowWindow", ctypes.wintypes.WORD),
        ("cbReserved2", ctypes.wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", ctypes.wintypes.HANDLE),
        ("hStdOutput", ctypes.wintypes.HANDLE),
        ("hStdError", ctypes.wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", ctypes.wintypes.HANDLE),
        ("hThread", ctypes.wintypes.HANDLE),
        ("dwProcessId", ctypes.wintypes.DWORD),
        ("dwThreadId", ctypes.wintypes.DWORD),
    ]


def _load_win32_launch_apis() -> tuple[Any, Any]:
    """Load user32/kernel32 with use_last_error=True and explicit 64-bit-safe argtypes/restype."""
    wintypes = ctypes.wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return user32, kernel32


def launch_win32_no_focus(
    executable: str,
    arguments: str = "",
    *,
    minimized: bool = True,
    restore_foreground_ms: int = 500,
    is_console: bool = False,
) -> int:
    """Launch an executable via Win32 CreateProcessW using SW_SHOWMINNOACTIVE / SW_SHOWNOACTIVATE.

    Also preserves the caller's foreground window so keyboard focus is never stolen from
    active editors (e.g., Cursor/VS Code).
    """
    user32, kernel32 = _load_win32_launch_apis()
    prev_hwnd = user32.GetForegroundWindow()

    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(_STARTUPINFOW)
    si.dwFlags = STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWMINNOACTIVE if minimized else SW_SHOWNOACTIVATE
    pi = _PROCESS_INFORMATION()

    cmd_line = f'"{executable}" {arguments}'.strip() if arguments else f'"{executable}"'
    buf = ctypes.create_unicode_buffer(cmd_line)
    creation_flags = CREATE_NEW_CONSOLE if is_console else 0

    created = kernel32.CreateProcessW(
        executable,
        buf,
        None,
        None,
        False,
        creation_flags,
        None,
        None,
        ctypes.byref(si),
        ctypes.byref(pi),
    )
    if not created:
        err = ctypes.get_last_error()
        raise OSError(f"CreateProcessW failed with Win32 error {err}")

    pid = int(pi.dwProcessId)
    kernel32.CloseHandle(pi.hThread)
    kernel32.CloseHandle(pi.hProcess)

    # Guard against Windows Explorer/Chromium/Electron forcing foreground focus after launch
    if prev_hwnd and restore_foreground_ms > 0:
        deadline = time.monotonic() + (restore_foreground_ms / 1000.0)
        while time.monotonic() < deadline:
            time.sleep(0.05)
            cur_hwnd = user32.GetForegroundWindow()
            if cur_hwnd and cur_hwnd != prev_hwnd:
                user32.ShowWindow(cur_hwnd, SW_SHOWNOACTIVATE)
                user32.SetForegroundWindow(prev_hwnd)
                break

    return pid


def open_workspace(alias: str, repository: JarvisRepository) -> dict[str, Any]:
    """Open an allowlisted workspace folder from SQLite without stealing keyboard focus."""
    normalized = alias.strip().lower()
    if not normalized:
        return make_result(
            "error",
            "workspace_open",
            "Please specify which workspace alias to open.",
        )

    ws = repository.get_workspace(normalized)
    if ws is None:
        available = [item["alias"] for item in repository.list_workspaces()]
        hint = f" Available workspaces: {', '.join(available)}." if available else " No workspaces are registered yet."
        return make_result(
            "error",
            "workspace_open",
            f"Workspace '{normalized}' is not in the allowlist.{hint}",
            {"alias": normalized, "available_workspaces": available},
        )

    folder_path = Path(ws["path"])
    if not folder_path.exists():
        return make_result(
            "error",
            "workspace_open",
            f"Workspace '{normalized}' path does not exist: {folder_path}",
            {"alias": normalized, "path": str(folder_path)},
        )

    explorer_exe = shutil.which("explorer.exe") or r"C:\Windows\explorer.exe"
    if not Path(explorer_exe).exists():
        return make_result(
            "error",
            "workspace_open",
            "Windows Explorer executable could not be located.",
        )

    try:
        open_in_bg = bool(ws.get("open_in_background", 1))
        pid = launch_win32_no_focus(
            explorer_exe,
            f'"{folder_path}"',
            minimized=open_in_bg,
        )
        return make_result(
            "ok",
            "workspace_open",
            f"Opened workspace {normalized} in the background, sir.",
            {
                "alias": normalized,
                "path": str(folder_path),
                "open_in_background": open_in_bg,
                "pid": pid,
            },
        )
    except Exception as exc:
        return make_result(
            "error",
            "workspace_open",
            f"Failed to open workspace '{normalized}': {exc}",
            {"alias": normalized, "path": str(folder_path)},
        )
