"""Windows media playback keys, confirmation-gated lock screen, and Focus Assist check."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from typing import Any

from backend.system_tools.contracts import make_result
from backend.system_tools.media_hush import MediaHush

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Static, zero-input WinRT query for the active Windows media transport session status.
_SMTC_STATUS_SCRIPT = (
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
    "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
    "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 "
    "-and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
    "function Await($t, $rt) { "
    "$nt = $asTaskGeneric.MakeGenericMethod($rt).Invoke($null, @($t)); "
    "$nt.Wait(2000) | Out-Null; $nt.Result }; "
    "$mt = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, "
    "Windows.Media.Control, ContentType=WindowsRuntime]; "
    "$mgr = Await ($mt::RequestAsync()) $mt; "
    "$s = $mgr.GetCurrentSession(); "
    "if ($null -eq $s) { 'NONE' } else { $s.GetPlaybackInfo().PlaybackStatus.ToString() }"
)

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


_media_hush: MediaHush | None = None


def set_media_hush(hush: MediaHush | None) -> None:
    """Let spoken play and pause commands know about media paused while Jarvis is busy."""
    global _media_hush
    _media_hush = hush


def _send_virtual_key(vk_code: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _get_media_playback_status() -> str | None:
    """Query the current Windows SMTC playback status via built-in WinRT (no extra dependency).

    Returns lowercase status (e.g. 'playing', 'paused', 'stopped', 'closed'), 'none' if no
    session exists, or None if querying SMTC is unavailable on this platform/environment.
    """
    if sys.platform != "win32":
        return None
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _SMTC_STATUS_SCRIPT],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        lines = [line.strip().lower() for line in proc.stdout.splitlines() if line.strip()]
        return lines[-1] if lines else None
    except Exception:
        return None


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

    settled = _media_hush.request(act) if _media_hush is not None else None
    if settled is not None:  # Takes effect when Jarvis returns to standby
        message = "Resuming media playback, sir." if settled == "play" else "Paused media playback, sir."
        return make_result("ok", f"media_{act}", message, {"key_sent": False})

    if act in ("play", "pause"):
        playback_status = _get_media_playback_status()
        if act == "pause":
            if playback_status in ("paused", "stopped", "closed"):
                return make_result(
                    "ok",
                    "media_pause",
                    "Media is already paused, sir.",
                    {"playback_status": playback_status, "key_sent": False},
                )
            if playback_status in ("none", None):
                return make_result(
                    "unsupported",
                    "media_pause",
                    "Could not confirm an active playing media session to pause.",
                    {"playback_status": playback_status, "key_sent": False},
                )
            try:
                _send_virtual_key(VK_MEDIA_PLAY_PAUSE)
                return make_result(
                    "ok",
                    "media_pause",
                    "Paused media playback, sir.",
                    {
                        "virtual_key": hex(VK_MEDIA_PLAY_PAUSE),
                        "playback_status": playback_status,
                        "key_sent": True,
                    },
                )
            except Exception as exc:
                return make_result(
                    "error",
                    "media_pause",
                    f"Failed to send pause key: {exc}",
                    {"exception": type(exc).__name__},
                )
        # act == "play"
        if playback_status == "playing":
            return make_result(
                "ok",
                "media_play",
                "Media is already playing, sir.",
                {"playback_status": playback_status, "key_sent": False},
            )
        if playback_status == "none":
            return make_result(
                "unsupported",
                "media_play",
                "No active Windows media session found to play.",
                {"playback_status": playback_status, "key_sent": False},
            )
        try:
            _send_virtual_key(VK_MEDIA_PLAY_PAUSE)
            return make_result(
                "ok",
                "media_play",
                "Resumed media playback, sir.",
                {
                    "virtual_key": hex(VK_MEDIA_PLAY_PAUSE),
                    "playback_status": playback_status,
                    "key_sent": True,
                },
            )
        except Exception as exc:
            return make_result(
                "error",
                "media_play",
                f"Failed to send play key: {exc}",
                {"exception": type(exc).__name__},
            )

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
