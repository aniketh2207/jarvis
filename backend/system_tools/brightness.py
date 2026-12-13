"""Windows display brightness control tool (WMI + DDC/CI via screen-brightness-control)."""

from __future__ import annotations

from typing import Any

from backend.system_tools.contracts import make_result


def control_brightness(
    operation: str,
    level: int | None = None,
    step: int = 10,
    display: int | str | None = None,
) -> dict[str, Any]:
    """Control display brightness (`get`, `set`, `increase`, `decrease`) with DDC/CI unsupported guard."""
    op = operation.strip().lower()
    valid_ops = {"get", "set", "increase", "decrease"}
    if op not in valid_ops:
        return make_result(
            "error",
            "brightness",
            f"Unsupported brightness operation '{operation}'.",
            {"supported_operations": sorted(valid_ops)},
        )

    try:
        import screen_brightness_control as sbc
    except Exception as exc:
        return make_result(
            "unsupported",
            f"brightness_{op}",
            f"Brightness control library is unavailable: {exc}",
        )

    try:
        monitors = sbc.list_monitors()
    except Exception as exc:
        return make_result(
            "unsupported",
            f"brightness_{op}",
            f"Could not enumerate controllable displays: {exc}",
        )

    if not monitors:
        return make_result(
            "unsupported",
            f"brightness_{op}",
            "No WMI or DDC/CI controllable monitors were detected.",
        )

    try:
        current_values = sbc.get_brightness(display=display)
        if not current_values:
            return make_result(
                "unsupported",
                f"brightness_{op}",
                "Monitor did not report brightness; DDC/CI may be blocked on this display.",
                {"monitors": monitors},
            )
        current = int(current_values[0])

        if op == "get":
            return make_result(
                "ok",
                "brightness_get",
                f"Screen brightness is currently {current} percent, sir.",
                {"brightness_percent": current, "all_displays": current_values, "monitors": monitors},
            )

        if op == "set":
            if level is None:
                return make_result(
                    "error",
                    "brightness_set",
                    "Please specify a brightness level between 0 and 100.",
                )
            if not (0 <= level <= 100):
                return make_result(
                    "error",
                    "brightness_set",
                    f"Brightness level {level} is out of range; it must be between 0 and 100.",
                    {"requested_level": level},
                )
            target = int(level)
        else:
            delta = abs(int(level if level is not None else step))
            if delta == 0:
                delta = step
            target = min(100, current + delta) if op == "increase" else max(0, current - delta)

        sbc.set_brightness(target, display=display)
        return make_result(
            "ok",
            f"brightness_{op}",
            f"Brightness set to {target} percent, sir.",
            {
                "previous_percent": current,
                "brightness_percent": target,
                "monitors": monitors,
            },
        )
    except sbc.ScreenBrightnessError as exc:
        return make_result(
            "unsupported",
            f"brightness_{op}",
            f"Display blocked WMI or DDC/CI brightness control: {exc}",
            {"monitors": monitors},
        )
    except Exception as exc:
        msg = str(exc)
        lowered = msg.lower()
        if any(tok in lowered for tok in ("ddc", "vcp", "wmi", "not supported", "unsupported")):
            return make_result(
                "unsupported",
                f"brightness_{op}",
                f"Monitor blocked DDC/CI brightness control: {msg}",
                {"monitors": monitors},
            )
        return make_result(
            "error",
            f"brightness_{op}",
            f"Failed to adjust brightness: {msg}",
            {"exception": type(exc).__name__, "monitors": monitors},
        )
