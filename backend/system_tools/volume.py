"""Windows Core Audio volume control tool (pycaw)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from backend.system_tools.contracts import make_result


RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


@contextmanager
def _com_scope() -> Iterator[None]:
    """Initialize COM on the calling thread and uninitialize cleanly if owned by this scope."""
    import comtypes

    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
    except (OSError, comtypes.COMError) as exc:
        code = getattr(exc, "winerror", None)
        if code is None:
            code = getattr(exc, "hresult", None)
        if code != RPC_E_CHANGED_MODE and RPC_E_CHANGED_MODE not in getattr(exc, "args", ()):
            raise
    try:
        yield
    finally:
        if initialized:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _get_endpoint_volume() -> Any:
    """Resolve the default audio output IAudioEndpointVolume interface."""
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    device = AudioUtilities.GetSpeakers()
    endpoint = getattr(device, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint
    interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def control_volume(
    operation: str,
    level: int | None = None,
    step: int = 10,
) -> dict[str, Any]:
    """Control Windows master speaker volume (`get`, `mute`, `unmute`, `set`, `increase`, `decrease`)."""
    op = operation.strip().lower()
    valid_ops = {"get", "mute", "unmute", "set", "increase", "decrease"}
    if op not in valid_ops:
        return make_result(
            "error",
            "volume",
            f"Unsupported volume operation '{operation}'.",
            {"supported_operations": sorted(valid_ops)},
        )

    try:
        with _com_scope():
            endpoint = _get_endpoint_volume()
            current_pct = round(float(endpoint.GetMasterVolumeLevelScalar()) * 100)
            is_muted = bool(endpoint.GetMute())

            if op == "get":
                state = "muted" if is_muted else f"{current_pct} percent"
                return make_result(
                    "ok",
                    "volume_get",
                    f"System volume is currently {state}, sir.",
                    {"volume_percent": current_pct, "muted": is_muted},
                )

            if op == "mute":
                endpoint.SetMute(1, None)
                return make_result(
                    "ok",
                    "volume_mute",
                    "System audio is now muted, sir.",
                    {"volume_percent": current_pct, "muted": True},
                )

            if op == "unmute":
                endpoint.SetMute(0, None)
                return make_result(
                    "ok",
                    "volume_unmute",
                    f"System audio is unmuted at {current_pct} percent, sir.",
                    {"volume_percent": current_pct, "muted": False},
                )

            if op == "set":
                if level is None:
                    return make_result(
                        "error",
                        "volume_set",
                        "Please specify a target volume level between 0 and 100.",
                    )
                if not (0 <= level <= 100):
                    return make_result(
                        "error",
                        "volume_set",
                        f"Volume level {level} is out of range; it must be between 0 and 100.",
                        {"requested_level": level},
                    )
                endpoint.SetMute(0, None)
                endpoint.SetMasterVolumeLevelScalar(level / 100.0, None)
                return make_result(
                    "ok",
                    "volume_set",
                    f"Volume set to {level} percent, sir.",
                    {"volume_percent": level, "muted": False},
                )

            delta = abs(int(level if level is not None else step))
            if delta == 0:
                delta = step
            new_level = (
                min(100, current_pct + delta)
                if op == "increase"
                else max(0, current_pct - delta)
            )
            endpoint.SetMute(0, None)
            endpoint.SetMasterVolumeLevelScalar(new_level / 100.0, None)
            verb = "increased" if op == "increase" else "decreased"
            return make_result(
                "ok",
                f"volume_{op}",
                f"Volume {verb} to {new_level} percent, sir.",
                {"previous_percent": current_pct, "volume_percent": new_level, "muted": False},
            )
    except Exception as exc:
        return make_result(
            "error",
            f"volume_{op}",
            f"Failed to adjust system volume: {exc}",
            {"exception": type(exc).__name__},
        )
