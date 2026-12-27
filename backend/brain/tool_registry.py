"""Strict JSON tool schemas and Python-gated executor for the 6 Windows system tools."""

from __future__ import annotations

import re
from typing import Any

from google.genai import types

from backend.config import CHIRP_FREE_TIER_CHARS_PER_MONTH
from backend.db.repository import JarvisRepository

from backend.system_tools.apps import ALLOWED_APPS, manage_app, resolve_app_spec
from backend.system_tools.brightness import control_brightness
from backend.system_tools.chrome import open_default_profile
from backend.system_tools.contracts import ConfirmationGate, make_result
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.notes import NoteCommand, run_note_command
from backend.system_tools.performance import get_performance_status
from backend.system_tools.questions import take_question
from backend.system_tools.risk import ToolRunner
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace

_YEAR_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_MAX_DB_READ_LIMIT = 25
_MODEL_NOTE_ACTIONS = frozenset({"add_note", "add_todo", "complete_todo"})


def _normalized(value: Any) -> str:
    return str(value).strip().lower()


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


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
            name="write_note",
            description=(
                "Save a note or to-do, or mark a to-do or note as done, when the user clearly asks for it. "
                "You cannot read notes or to-dos."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["add_note", "add_todo", "complete_todo"],
                    },
                    "text": {
                        "type": "string",
                        "description": "The note or to-do in the user's own words.",
                    },
                },
                "required": ["operation", "text"],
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
        self.runner = ToolRunner(repository=repository, confirmation_gate=confirmation_gate)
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
            op = _normalized(params.get("operation", "get"))
            return self.runner.run(
                "volume", op, lambda: control_volume(op, level=_optional_int(params.get("level")))
            )

        if name == "control_brightness":
            op = _normalized(params.get("operation", "get"))
            return self.runner.run(
                "brightness",
                op,
                lambda: control_brightness(op, level=_optional_int(params.get("level"))),
            )

        if name == "control_media_focus":
            act = _normalized(params.get("action", ""))
            return self.runner.run(
                "media_focus",
                act,
                lambda: control_media_focus(act),
                pending_kwargs={"action": act},
                prompt="Locking the screen needs confirmation." if act == "lock_screen" else None,
            )

        if name == "open_workspace":
            alias = str(params.get("alias", ""))
            return self.runner.run(
                "workspace", "open", lambda: open_workspace(alias, self.repository)
            )

        if name == "manage_app":
            op = _normalized(params.get("operation", ""))
            app_name = str(params.get("app_name", ""))
            spec = resolve_app_spec(app_name)
            if spec is None:
                return self.runner.refuse(
                    f"'{app_name}' is not in the reviewed application allowlist.",
                    {"requested_app": app_name, "allowed_apps": sorted(ALLOWED_APPS)},
                )
            return self.runner.run(
                "apps",
                op,
                lambda: open_default_profile(op, spec.canonical, self.repository)
                or manage_app(op, app_name),
                target=spec.canonical,
                pending_action=f"app_{op}",
                pending_kwargs={"operation": op, "app_name": spec.canonical},
                prompt=f"Closing {spec.display_name} needs confirmation.",
                always_ask=op == "close",  # The model may have guessed, so the user decides
            )

        if name == "get_performance_status":
            metric = _normalized(params.get("metric", "summary"))
            return self.runner.run("performance", metric, lambda: get_performance_status(metric))

        if name == "write_note":
            op = _normalized(params.get("operation", ""))
            if op not in _MODEL_NOTE_ACTIONS:  # The model may write notes but never read them
                return self.runner.refuse("The model can only add notes or complete to-dos.")
            command = NoteCommand(op, str(params.get("text", "")).strip())  # type: ignore[arg-type]
            result = self.runner.run(
                "notes",
                op,
                lambda: run_note_command(self.repository, command, show_text=False),
            )
            take_question(result)  # Only for local replies; the model asks its own
            return result

        if name == "read_database":
            query_type = _normalized(params.get("query_type", ""))
            return self.runner.run(
                "database", query_type, lambda: self._execute_read_database(params)
            )

        return self.runner.refuse(f"Unknown or unregistered tool '{name}'.")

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
