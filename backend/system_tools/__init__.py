"""Windows system tools package for Jarvis v1 (Phase 2)."""

from backend.system_tools.apps import ALLOWED_APPS, manage_app, resolve_app_spec
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate, PendingConfirmation, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.performance import get_performance_status
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace

__all__ = [
    "ALLOWED_APPS",
    "ConfirmationGate",
    "PendingConfirmation",
    "control_brightness",
    "control_media_focus",
    "control_volume",
    "get_performance_status",
    "make_result",
    "manage_app",
    "open_workspace",
    "resolve_app_spec",
]
