"""Strict JSON tool schemas and Python-gated executor for the 6 Windows system tools."""

from __future__ import annotations

from typing import Any

from google.genai import types

from backend.db.repository import JarvisRepository
from backend.system_tools.apps import ALLOWED_APPS, manage_app
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.performance import get_performance_status
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace


def build_gemini_tool_declarations() -> types.Tool:
    """Build strict JSON declarations for the 6 Windows system tools."""
    allowed_app_list = ", ".join(sorted(ALLOWED_APPS.keys()))
    declarations = [
        types.FunctionDeclaration(
            name="control_volume",
            description="Control Windows master speaker volume (get, mute, unmute, set, increase, decrease).",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["get", "mute", "unmute", "set", "increase", "decrease"],
                    },
                    "level": {
                        "type": "integer",
                        "description": "Target volume (0-100) for 'set', or delta step for 'increase'/'decrease'.",
                    },
                },
                "required": ["operation"],
            },
        ),
        types.FunctionDeclaration(
            name="control_brightness",
            description="Control monitor brightness via WMI/DDC-CI (get, set, increase, decrease).",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["get", "set", "increase", "decrease"],
                    },
                    "level": {
                        "type": "integer",
                        "description": "Target brightness (0-100) for 'set', or delta step for 'increase'/'decrease'.",
                    },
                },
                "required": ["operation"],
            },
        ),
        types.FunctionDeclaration(
            name="control_media_focus",
            description=(
                "Send Win32 virtual media keys (play_pause, next_track, prev_track, stop_media), "
                "toggle focus_assist, or request confirmation-gated lock_screen."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "play_pause",
                            "next_track",
                            "prev_track",
                            "stop_media",
                            "focus_assist",
                            "lock_screen",
                        ],
                    },
                },
                "required": ["action"],
            },
        ),
        types.FunctionDeclaration(
            name="open_workspace",
            description="Open an allowlisted workspace folder from SQLite without stealing keyboard focus.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "alias": {
                        "type": "string",
                        "description": "Registered workspace alias (e.g., 'jarvis').",
                    },
                },
                "required": ["alias"],
            },
        ),
        types.FunctionDeclaration(
            name="manage_app",
            description=(
                f"Open an allowlisted application without stealing focus, or close it gracefully via WM_CLOSE. "
                f"Allowlisted apps: {allowed_app_list}."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["open", "close"],
                    },
                    "app_name": {
                        "type": "string",
                        "description": "Application alias from the allowlist.",
                    },
                },
                "required": ["operation", "app_name"],
            },
        ),
        types.FunctionDeclaration(
            name="get_performance_status",
            description="Read Windows CPU, RAM, disk, battery, or top resource-consuming processes.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "metric": {
                        "type": "string",
                        "enum": ["summary", "cpu", "ram", "disk", "battery", "processes"],
                    },
                },
                "required": ["metric"],
            },
        ),
    ]
    return types.Tool(function_declarations=declarations)


class ToolExecutor:
    """Executes tool calls from Vertex AI while enforcing Python confirmation gates."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        confirmation_gate: ConfirmationGate,
    ) -> None:
        self.repository = repository
        self.confirmation_gate = confirmation_gate
        self.gemini_tool = build_gemini_tool_declarations()

    def execute(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a registered system tool and return its strict JSON status envelope."""
        params = dict(args or {})

        if name == "control_volume":
            op = str(params.get("operation", "get"))
            level = params.get("level")
            return control_volume(op, level=int(level) if level is not None else None)

        if name == "control_brightness":
            op = str(params.get("operation", "get"))
            level = params.get("level")
            return control_brightness(op, level=int(level) if level is not None else None)

        if name == "control_media_focus":
            act = str(params.get("action", ""))
            # LLM can NEVER pass _python_confirmed=True
            res = control_media_focus(act, _python_confirmed=False)
            if res.get("status") == "needs_confirmation":
                self.confirmation_gate.set_pending(
                    tool_name="media_focus",
                    action="lock_screen",
                    kwargs={"action": "lock_screen"},
                    prompt_message=res["message"],
                )
            return res

        if name == "open_workspace":
            alias = str(params.get("alias", ""))
            return open_workspace(alias, self.repository)

        if name == "manage_app":
            op = str(params.get("operation", ""))
            app_name = str(params.get("app_name", ""))
            # LLM can NEVER pass _python_confirmed=True
            res = manage_app(op, app_name, _python_confirmed=False)
            if res.get("status") == "needs_confirmation":
                self.confirmation_gate.set_pending(
                    tool_name="apps",
                    action="app_close",
                    kwargs={
                        "operation": "close",
                        "app_name": str(res.get("data", {}).get("app", app_name)),
                    },
                    prompt_message=res["message"],
                )
            return res

        if name == "get_performance_status":
            metric = str(params.get("metric", "summary"))
            return get_performance_status(metric)

        return make_result(
            "error",
            name or "unknown_tool",
            f"Unknown or unregistered tool '{name}'.",
        )
