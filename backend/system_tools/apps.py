"""Allowlisted application launcher (non-focus-stealing) and graceful WM_CLOSE tool."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from backend.system_tools.contracts import make_result
from backend.system_tools.risk import get_risk
from backend.system_tools.workspace import launch_win32_no_focus

WM_CLOSE = 0x0010
SMTO_ABORTIFHUNG = 0x0002


@dataclass(frozen=True)
class AppSpec:
    canonical: str
    display_name: str
    process_names: tuple[str, ...]
    candidate_paths: tuple[str, ...]
    which_names: tuple[str, ...]
    arguments: str = ""
    hosted_title: str | None = None  # Windows shows some of its own apps inside a shared host


def _expand_candidates(*raw_paths: str) -> tuple[str, ...]:
    return tuple(os.path.expandvars(p) for p in raw_paths)


ALLOWED_APPS: dict[str, AppSpec] = {
    "notepad": AppSpec(
        canonical="notepad",
        display_name="Notepad",
        process_names=("notepad.exe",),
        candidate_paths=(r"C:\Windows\System32\notepad.exe",),
        which_names=("notepad.exe",),
    ),
    "calculator": AppSpec(
        canonical="calculator",
        display_name="Calculator",
        process_names=("CalculatorApp.exe", "calc.exe"),
        candidate_paths=(r"C:\Windows\System32\calc.exe",),
        which_names=("calc.exe",),
        hosted_title="Calculator",
    ),
    "explorer": AppSpec(
        canonical="explorer",
        display_name="File Explorer",
        process_names=("explorer.exe",),
        candidate_paths=(r"C:\Windows\explorer.exe",),
        which_names=("explorer.exe",),
    ),
    "terminal": AppSpec(
        canonical="terminal",
        display_name="Windows Terminal",
        process_names=("WindowsTerminal.exe",),
        candidate_paths=_expand_candidates(
            r"%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe",
        ),
        which_names=("wt.exe",),
    ),
    "task_manager": AppSpec(
        canonical="task_manager",
        display_name="Task Manager",
        process_names=("Taskmgr.exe",),
        candidate_paths=(r"C:\Windows\System32\Taskmgr.exe",),
        which_names=("Taskmgr.exe",),
    ),
    "settings": AppSpec(
        canonical="settings",
        display_name="Settings",
        process_names=("SystemSettings.exe",),
        # Windows only opens Settings through its link, not by starting SystemSettings.exe
        candidate_paths=(r"C:\Windows\explorer.exe",),
        which_names=("explorer.exe",),
        arguments="ms-settings:",
        hosted_title="Settings",
    ),
    "vscode": AppSpec(
        canonical="vscode",
        display_name="Visual Studio Code",
        process_names=("Code.exe",),
        candidate_paths=_expand_candidates(
            r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
            r"C:\Program Files\Microsoft VS Code\Code.exe",
        ),
        which_names=("code.exe",),
    ),
    "cursor": AppSpec(
        canonical="cursor",
        display_name="Cursor",
        process_names=("Cursor.exe",),
        candidate_paths=_expand_candidates(
            r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe",
            r"%LOCALAPPDATA%\cursor\Cursor.exe",
            r"C:\Program Files\cursor\Cursor.exe",
        ),
        which_names=("cursor.exe",),
    ),
    "chrome": AppSpec(
        canonical="chrome",
        display_name="Google Chrome",
        process_names=("chrome.exe",),
        candidate_paths=(
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ),
        which_names=("chrome.exe",),
    ),
    "edge": AppSpec(
        canonical="edge",
        display_name="Microsoft Edge",
        process_names=("msedge.exe",),
        candidate_paths=(
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
        which_names=("msedge.exe",),
    ),
}

APP_ALIASES: dict[str, str] = {
    "notepad": "notepad",
    "notes": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "explorer": "explorer",
    "file explorer": "explorer",
    "files": "explorer",
    "terminal": "terminal",
    "windows terminal": "terminal",
    "wt": "terminal",
    "task manager": "task_manager",
    "taskmgr": "task_manager",
    "settings": "settings",
    "windows settings": "settings",
    "system settings": "settings",
    "pc settings": "settings",
    "vscode": "vscode",
    "vs code": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "cursor": "cursor",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "ms edge": "edge",
}


def resolve_app_spec(app_name: str) -> AppSpec | None:
    key = " ".join(app_name.strip().lower().split())
    canonical = APP_ALIASES.get(key)
    return ALLOWED_APPS.get(canonical) if canonical else None


def _resolve_executable(spec: AppSpec) -> str | None:
    for candidate in spec.candidate_paths:
        if Path(candidate).exists():
            return candidate
    for bin_name in spec.which_names:
        found = shutil.which(bin_name)
        if found and Path(found).exists():
            return found
    return None


def _load_win32_user32_close_api() -> tuple[Any, Any]:
    """Load user32 with explicit 64-bit-safe argtypes/restype for window enumeration and WM_CLOSE."""
    wintypes = ctypes.wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    enum_proc_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HWND,
        wintypes.LPARAM,
    )

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL

    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int

    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    return user32, enum_proc_type


def _get_window_class(user32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    length = user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value if length > 0 else ""


def _get_window_title(user32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    length = user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value if length > 0 else ""


def _send_wm_close_to_pids(
    target_pids: set[int],
    *,
    class_names: frozenset[str] | None = None,
    exact_titles: frozenset[str] | None = None,
) -> int:
    """Enumerate top-level windows belonging to `target_pids` and send WM_CLOSE gracefully.

    When `class_names` is provided, only windows whose Win32 class name matches are signaled
    (used to restrict explorer.exe closes strictly to `CabinetWClass` folder windows).
    When `exact_titles` is provided, only windows matching one of those titles are signaled
    (used for UWP apps hosted inside `ApplicationFrameHost.exe`, such as Windows 11 Calculator).
    """
    if not target_pids:
        return 0

    user32, enum_proc_type = _load_win32_user32_close_api()
    closed_windows = 0

    def _callback(hwnd: int, _lparam: int) -> bool:
        nonlocal closed_windows
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) not in target_pids:
            return True
        if class_names is not None and _get_window_class(user32, hwnd) not in class_names:
            return True
        if exact_titles is not None and _get_window_title(user32, hwnd) not in exact_titles:
            return True

        result = ctypes.c_size_t()
        sent = user32.SendMessageTimeoutW(
            hwnd,
            WM_CLOSE,
            0,
            0,
            SMTO_ABORTIFHUNG,
            2000,
            ctypes.byref(result),
        )
        if sent:
            closed_windows += 1
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return closed_windows


def _find_pids_by_name(process_names: set[str]) -> set[int]:
    matching_pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if pname in process_names:
                matching_pids.add(int(proc.info["pid"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return matching_pids


def manage_app(
    operation: str,
    app_name: str,
    *,
    _python_confirmed: bool = False,
) -> dict[str, Any]:
    """Open an allowlisted app without stealing focus, or close it gracefully via WM_CLOSE."""
    op = operation.strip().lower()
    if op not in ("open", "close"):
        return make_result(
            "error",
            "app_manage",
            f"Unsupported app operation '{operation}'; expected 'open' or 'close'.",
        )

    spec = resolve_app_spec(app_name)
    if spec is None:
        return make_result(
            "error",
            f"app_{op}",
            f"'{app_name}' is not in the reviewed application allowlist.",
            {"requested_app": app_name, "allowed_apps": sorted(ALLOWED_APPS.keys())},
        )

    if op == "open":
        exe = _resolve_executable(spec)
        if exe is None:
            return make_result(
                "error",
                "app_open",
                f"{spec.display_name} executable was not found on this machine.",
                {"app": spec.canonical},
            )
        try:
            pid = launch_win32_no_focus(exe, spec.arguments, minimized=False)
            return make_result(
                "ok",
                "app_open",
                f"Opened {spec.display_name} in the background, sir.",
                {"app": spec.canonical, "executable": exe, "pid": pid},
            )
        except Exception as exc:
            return make_result(
                "error",
                "app_open",
                f"Failed to launch {spec.display_name}: {exc}",
                {"app": spec.canonical},
            )

    # Second check behind the ToolRunner checkpoint, using the same risk registry
    if get_risk("apps", "close", spec.canonical) == "destructive" and not _python_confirmed:
        return make_result(
            "needs_confirmation",
            "app_close",
            f"Closing {spec.display_name} may lose unsaved work. Please say 'confirm' to close it.",
            {
                "requires_confirmation": True,
                "pending_action": "app_close",
                "app": spec.canonical,
            },
        )

    target_names = {name.lower() for name in spec.process_names}
    matching_pids = _find_pids_by_name(target_names)

    if not matching_pids:
        return make_result(
            "error",
            "app_close",
            f"{spec.display_name} is not currently running, sir.",
            {"app": spec.canonical},
        )

    try:
        # Restrict explorer.exe close strictly to File Explorer folder windows (CabinetWClass)
        # so the Windows shell, desktop, and taskbar are never sent WM_CLOSE.
        class_filter = frozenset({"CabinetWClass"}) if spec.canonical == "explorer" else None
        closed_count = _send_wm_close_to_pids(matching_pids, class_names=class_filter)

        if closed_count == 0 and spec.hosted_title is not None:
            host_pids = _find_pids_by_name({"applicationframehost.exe"})
            if host_pids:
                closed_count = _send_wm_close_to_pids(
                    host_pids,
                    class_names=frozenset({"ApplicationFrameWindow"}),
                    exact_titles=frozenset({spec.hosted_title}),
                )

        if closed_count == 0:
            if spec.canonical == "explorer":
                return make_result(
                    "error",
                    "app_close",
                    "No open File Explorer folder windows were found to close, sir.",
                    {"app": spec.canonical, "pids": sorted(matching_pids)},
                )
            return make_result(
                "error",
                "app_close",
                f"Found {spec.display_name} running, but no visible top-level window accepted WM_CLOSE.",
                {"app": spec.canonical, "pids": sorted(matching_pids)},
            )
        return make_result(
            "ok",
            "app_close",
            f"Sent graceful close request to {spec.display_name}, sir.",
            {"app": spec.canonical, "windows_signaled": closed_count, "pids": sorted(matching_pids)},
        )
    except Exception as exc:
        return make_result(
            "error",
            "app_close",
            f"Failed to close {spec.display_name}: {exc}",
            {"app": spec.canonical},
        )
