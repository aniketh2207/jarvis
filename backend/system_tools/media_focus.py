"""Windows media playback keys, confirmation-gated lock screen, and Focus Assist check."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

from backend.system_tools.contracts import make_result

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

_MEDIA_KEYS = {
    "play_pause": (VK_MEDIA_PLAY_PAUSE, "Toggled media playback, sir."),
    "play": (VK_MEDIA_PLAY_PAUSE, "Toggled media playback, sir."),
    "pause": (VK_MEDIA_PLAY_PAUSE, "Toggled media playback, sir."),
    "next": (VK_MEDIA_NEXT_TRACK, "Skipped to the next track, sir."),
    "next_track": (VK_MEDIA_NEXT_TRACK, "Skipped to the next track, sir."),
    "previous": (VK_MEDIA_PREV_TRACK, "Returned to the previous track, sir."),
    "prev": (VK_MEDIA_PREV_TRACK, "Returned to the previous track, sir."),
    "previous_track": (VK_MEDIA_PREV_TRACK, "Returned to the previous track, sir."),
    "stop_media": (VK_MEDIA_STOP, "Stopped media playback, sir."),
}


def _send_virtual_key(vk_code: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _toggle_focus_assist_or_unsupported() -> dict[str, Any]:
    """Attempt Windows Focus Assist / Do Not Disturb toggle or return explicit unsupported."""
    # Windows 11 (build >= 22000) moved Focus Assist / Do Not Disturb into private WNF state
    # with no documented public Win32 API. Report unsupported honestly per Zero Silent Fails rule.
    if sys.platform != "win32":
        return make_result(
            "unsupported",
            "focus_assist",
            "Focus Assist is only applicable on Windows.",
        )

    build = sys.getwindowsversion().build
    return make_result(
        "unsupported",
        "focus_assist",
        f"Windows 11 (build {build}) restricts programmatic Focus Assist toggling; "
        "no public Win32 API is available.",
        {"windows_build": build},
    )


def control_media_focus(
    action: str,
    *,
    _python_confirmed: bool = False,
) -> dict[str, Any]:
    """Execute Win32 media keys, confirmation-gated lock screen, or Focus Assist toggle."""
    act = action.strip().lower()

    if act in _MEDIA_KEYS:
        vk_code, spoken_msg = _MEDIA_KEYS[act]
        try:
            _send_virtual_key(vk_code)
            return make_result(
                "ok",
                f"media_{act}",
                spoken_msg,
                {"virtual_key": hex(vk_code)},
            )
        except Exception as exc:
            return make_result(
                "error",
                f"media_{act}",
                f"Failed to send media key: {exc}",
                {"exception": type(exc).__name__},
            )

    if act in ("focus_assist", "focus_assist_on", "focus_assist_off", "do_not_disturb"):
        return _toggle_focus_assist_or_unsupported()

    if act in ("lock_screen", "lock_pc", "lock"):
        if not _python_confirmed:
            return make_result(
                "needs_confirmation",
                "lock_screen",
                "Locking the workstation requires confirmation. Please say 'confirm' to lock the screen.",
                {"requires_confirmation": True, "pending_action": "lock_screen"},
            )
        try:
            ok = bool(ctypes.windll.user32.LockWorkStation())
            if not ok:
                return make_result(
                    "error",
                    "lock_screen",
                    "Windows refused the LockWorkStation request.",
                )
            return make_result(
                "ok",
                "lock_screen",
                "Workstation locked, sir.",
                {"locked": True},
            )
        except Exception as exc:
            return make_result(
                "error",
                "lock_screen",
                f"Failed to lock workstation: {exc}",
                {"exception": type(exc).__name__},
            )

    return make_result(
        "error",
        "media_focus",
        f"Unknown media or focus action '{action}'.",
    )
