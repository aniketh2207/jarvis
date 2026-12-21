"""Strict JSON tool schemas and Python-gated executor for the 6 Windows system tools."""

from __future__ import annotations

import re
from typing import Any

from google.genai import types

from backend.config import CHIRP_FREE_TIER_CHARS_PER_MONTH
from backend.db.repository import JarvisRepository

_YEAR_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_MAX_DB_READ_LIMIT = 25
from backend.system_tools.apps import ALLOWED_APPS, manage_app
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.performance import get_performance_status
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace


def build_gemini_tool_declarations(
    workspace_aliases: list[str] | None = None,
) -> types.Tool:
    """Build strict JSON declarations for the 6 Windows system tools."""
    allowed_app_list = ", ".join(sorted(ALLOWED_APPS.keys()))
    aliases = [a.strip() for a in (workspace_aliases or []) if a.strip()]
    ws_schema: dict[str, Any] = {
        "type": "string",
        "description": (
            f"Registered workspace alias. Available: {', '.join(aliases)}."
            if aliases
            else "Registered workspace alias (e.g., 'jarvis')."
        ),
    }
    if aliases:
        ws_schema["enum"] = aliases
    ws_desc = (
        f"Open an allowlisted workspace folder from SQLite without stealing keyboard focus. "
        f"Registered aliases: {', '.join(aliases)}."
        if aliases
        else "Open an allowlisted workspace folder from SQLite without stealing keyboard focus."
    )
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
                "Send Win32 virtual media keys (play, pause, play_pause, next_track, prev_track, stop_media), "
                "toggle focus_assist, or request confirmation-gated lock_screen."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "play",
                            "pause",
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
            description=ws_desc,
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "alias": ws_schema,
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
        types.FunctionDeclaration(
            name="read_database",
            description=(
                "Read-only access to Jarvis's local SQLite database (no SQL or writes allowed). "
                "Supports monthly cost summary, recent interactions, recent cost entries, "
                "registered workspaces, and recent errors."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "query_type": {
                        "type": "string",
                        "enum": [
                            "cost_summary",
                            "recent_interactions",
                            "recent_costs",
                            "workspaces",
                            "errors",
                        ],
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max rows to return for list queries (1-25, default 5).",
                    },
                    "year_month": {
                        "type": "string",
                        "description": "Optional UTC month filter in YYYY-MM format for cost_summary.",
                    },
                },
                "required": ["query_type"],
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
        daily_cap: int = 100,
        chirp_free_tier_limit: int = CHIRP_FREE_TIER_CHARS_PER_MONTH,
    ) -> None:
        self.repository = repository
        self.confirmation_gate = confirmation_gate
        self.daily_cap = daily_cap
        self.chirp_free_tier_limit = chirp_free_tier_limit
        self._gemini_tool = self.build_gemini_tool()

    def get_workspace_aliases(self) -> list[str]:
        """Fetch currently registered workspace aliases from SQLite."""
        return [str(ws["alias"]) for ws in self.repository.list_workspaces()]

    def build_gemini_tool(self) -> types.Tool:
        """Build fresh Gemini tool declarations including live SQLite workspace aliases."""
        tool = build_gemini_tool_declarations(self.get_workspace_aliases())
        self._gemini_tool = tool
        return tool

    @property
    def gemini_tool(self) -> types.Tool:
        return self._gemini_tool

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

        if name == "read_database":
            return self._execute_read_database(params)

        return make_result(
            "error",
            name or "unknown_tool",
            f"Unknown or unregistered tool '{name}'.",
        )

    def _execute_read_database(self, params: dict[str, Any]) -> dict[str, Any]:
        """Safely serve allowlisted read-only queries against Jarvis's SQLite database."""
        query_type = str(params.get("query_type", "")).strip().lower()
        raw_limit = params.get("limit", 5)
        try:
            limit = max(1, min(_MAX_DB_READ_LIMIT, int(raw_limit)))
        except (TypeError, ValueError):
            limit = 5

        try:
            if query_type == "cost_summary":
                raw_ym = params.get("year_month")
                year_month: str | None = None
                if raw_ym is not None and str(raw_ym).strip():
                    candidate = str(raw_ym).strip()
                    if not _YEAR_MONTH_RE.match(candidate):
                        return make_result(
                            "error",
                            "read_database",
                            f"Invalid year_month '{candidate}'; expected YYYY-MM format.",
                        )
                    year_month = candidate
                summary, vertex_today = self.repository.get_telemetry_snapshot(
                    chirp_free_tier_limit=self.chirp_free_tier_limit,
                    year_month=year_month,
                )
                summary["vertex_today"] = vertex_today
                summary["vertex_daily_cap"] = self.daily_cap
                return make_result(
                    "ok",
                    "read_database",
                    (
                        f"In {summary['year_month']}, you made {summary['total_interactions']} commands, "
                        f"spent ₹{summary['total_cost_inr']:.4f} "
                        f"({vertex_today}/{self.daily_cap} Vertex calls today), "
                        f"with {summary['chirp_free_tier_remaining']:,} Chirp characters remaining."
                    ),
                    summary,
                )

            if query_type == "recent_interactions":
                rows = self.repository.list_recent_interactions(limit=limit)
                return make_result(
                    "ok",
                    "read_database",
                    f"Retrieved the last {len(rows)} interactions.",
                    {"rows": rows, "count": len(rows)},
                )

            if query_type == "recent_costs":
                rows = self.repository.list_recent_costs(limit=limit)
                return make_result(
                    "ok",
                    "read_database",
                    f"Retrieved the last {len(rows)} cost ledger entries.",
                    {"rows": rows, "count": len(rows)},
                )

            if query_type == "workspaces":
                rows = self.repository.list_workspaces()
                aliases = [str(ws["alias"]) for ws in rows]
                msg = (
                    f"Registered workspaces: {', '.join(aliases)}."
                    if aliases
                    else "No workspaces are registered yet."
                )
                return make_result(
                    "ok",
                    "read_database",
                    msg,
                    {"workspaces": rows, "count": len(rows)},
                )

            if query_type == "errors":
                rows = self.repository.list_recent_errors(limit=limit)
                return make_result(
                    "ok",
                    "read_database",
                    f"Retrieved the last {len(rows)} failed or unsupported interactions.",
                    {"rows": rows, "count": len(rows)},
                )

            return make_result(
                "error",
                "read_database",
                f"Unsupported read_database query_type '{query_type}'.",
                {
                    "supported_query_types": [
                        "cost_summary",
                        "recent_interactions",
                        "recent_costs",
                        "workspaces",
                        "errors",
                    ]
                },
            )
        except Exception as exc:
            return make_result(
                "error",
                "read_database",
                f"Failed to read database: {exc}",
                {"query_type": query_type},
            )
