"""Single risk registry and checkpoint that every tool action must pass through."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Literal

from backend.system_tools.contracts import ConfirmationGate, make_result

if TYPE_CHECKING:
    from backend.db.repository import JarvisRepository

logger = logging.getLogger(__name__)

RiskLevel = Literal["read", "reversible", "destructive"]

# The only place risk levels are set. An action missing from here is refused.
ACTION_RISKS: dict[tuple[str, str], RiskLevel] = {
    ("volume", "get"): "read",
    ("volume", "set"): "reversible",
    ("volume", "increase"): "reversible",
    ("volume", "decrease"): "reversible",
    ("volume", "mute"): "reversible",
    ("volume", "unmute"): "reversible",
    ("brightness", "get"): "read",
    ("brightness", "set"): "reversible",
    ("brightness", "increase"): "reversible",
    ("brightness", "decrease"): "reversible",
    ("media_focus", "play"): "reversible",
    ("media_focus", "pause"): "reversible",
    ("media_focus", "play_pause"): "reversible",
    ("media_focus", "next_track"): "reversible",
    ("media_focus", "prev_track"): "reversible",
    ("media_focus", "stop_media"): "reversible",
    ("media_focus", "focus_assist"): "reversible",
    ("media_focus", "lock_screen"): "destructive",
    ("workspace", "open"): "reversible",
    ("apps", "open"): "reversible",
    ("apps", "close"): "destructive",
    ("performance", "summary"): "read",
    ("performance", "cpu"): "read",
    ("performance", "ram"): "read",
    ("performance", "disk"): "read",
    ("performance", "battery"): "read",
    ("performance", "processes"): "read",
    ("performance", "battery_ram"): "read",
    ("performance", "cpu_ram"): "read",
    ("performance", "battery_cpu"): "read",
    ("timers", "list"): "read",
    ("timers", "set"): "reversible",
    ("timers", "add"): "reversible",
    ("timers", "subtract"): "reversible",
    ("timers", "change"): "reversible",
    ("timers", "snooze"): "reversible",
    ("timers", "rename"): "reversible",
    ("timers", "cancel"): "reversible",
    ("notes", "add_note"): "reversible",
    ("notes", "add_todo"): "reversible",
    ("notes", "complete_todo"): "reversible",
    ("notes", "edit"): "reversible",
    ("notes", "append"): "reversible",
    ("notes", "undo"): "reversible",
    ("notes", "delete"): "destructive",
    ("notes", "export"): "reversible",
    ("notes", "list_todos"): "read",
    ("notes", "list_notes"): "read",
    ("notes", "read_last"): "read",
    ("notes", "summarize"): "read",
    ("web", "search"): "read",
    ("location", "read"): "read",
    ("location", "set"): "reversible",
    ("location", "forget"): "reversible",
    ("clipboard", "read"): "read",
    ("clipboard", "summarize"): "read",
    ("clipboard", "rewrite"): "reversible",
    ("clipboard", "restore"): "reversible",
    ("screen", "capture"): "read",  # Also asks once per start, see FastPathRouter
    ("screen", "follow_up"): "read",  # Sends the same, already approved picture again
    ("screen", "copy"): "reversible",
    ("watch", "start"): "read",  # Also asks every time, see FastPathRouter
    ("watch", "stop"): "reversible",
    ("watch", "status"): "read",
    ("chrome", "open"): "reversible",
    ("chrome", "open_site"): "reversible",
    ("chrome", "search"): "reversible",
    ("chrome", "new_tab"): "reversible",
    ("chrome", "set_default"): "reversible",
    ("chrome", "forget_default"): "reversible",
    ("chrome", "read_profiles"): "read",
    ("database", "cost_summary"): "read",
    ("database", "recent_interactions"): "read",
    ("database", "recent_costs"): "read",
    ("database", "workspaces"): "read",
    ("database", "errors"): "read",
}

# Exceptions for one target. A new app is destructive to close until listed here.
TARGET_RISKS: dict[tuple[str, str, str], RiskLevel] = {
    ("apps", "close", "calculator"): "reversible",
    ("apps", "close", "explorer"): "reversible",
    ("apps", "close", "task_manager"): "reversible",
    ("apps", "close", "settings"): "reversible",
    # Editors auto-save, so closing them does not lose work.
    ("apps", "close", "vscode"): "reversible",
    ("apps", "close", "cursor"): "reversible",
}


def get_risk(tool: str, action: str, target: str | None = None) -> RiskLevel | None:
    """Return the registered risk level, or None when the action has no label."""
    if target is not None and (tool, action, target) in TARGET_RISKS:
        return TARGET_RISKS[(tool, action, target)]
    return ACTION_RISKS.get((tool, action))


class ToolRunner:
    """Runs tool actions, holding destructive ones for confirmation and logging each call."""

    def __init__(self, *, repository: JarvisRepository, confirmation_gate: ConfirmationGate) -> None:
        self.repository = repository
        self.confirmation_gate = confirmation_gate

    def run(
        self,
        tool: str,
        action: str,
        handler: Callable[[], dict[str, Any]],
        *,
        target: str | None = None,
        pending_action: str | None = None,
        pending_kwargs: dict[str, Any] | None = None,
        prompt: str | None = None,
        always_ask: bool = False,
    ) -> dict[str, Any]:
        """Run a read or reversible action; hold a destructive one without calling `handler`.

        `always_ask` holds an action that would normally run straight away.
        """
        risk = get_risk(tool, action, target)
        if risk is None:
            return self.refuse(f"Refused: '{tool} {action}' is not a registered action.")
        if always_ask:
            risk = "destructive"
        if risk == "destructive":
            pending = self.confirmation_gate.set_pending(
                tool_name=tool,
                action=pending_action or action,
                kwargs=pending_kwargs or {},
                prompt_message=prompt or f"Confirm {tool} {action}?".replace("_", " "),
                risk_action=action,
            )
            self._audit(tool, action, risk, confirmed=False, status="needs_confirmation")
            return make_result(
                "needs_confirmation",
                pending.action,
                pending.prompt_message,
                {"requires_confirmation": True, "pending_action": pending.action},
            )
        return self._execute(tool, action, risk, handler, confirmed=False)

    def refuse(self, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Reject a request and log it without its names, which may be the model's own text."""
        self._audit("unknown", "unknown", "unknown", confirmed=False, status="error")
        return make_result("error", "refused", message, data)

    def run_confirmed(self, handler: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run the pending action after the user's spoken yes, using up the confirmation."""
        pending = self.confirmation_gate.pop_active()
        if pending is None:
            return make_result("error", "confirmation", "There is nothing waiting for confirmation.")
        return self._execute(
            pending.tool_name,
            pending.risk_action or pending.action,
            "destructive",
            handler,
            confirmed=True,
        )

    def _execute(
        self,
        tool: str,
        action: str,
        risk: str,
        handler: Callable[[], dict[str, Any]],
        *,
        confirmed: bool,
    ) -> dict[str, Any]:
        try:
            result = handler()
        except Exception as exc:
            logger.exception("Tool %s %s failed", tool, action)
            result = make_result("error", tool, f"{tool} {action} failed: {exc}".replace("_", " "))
        self._audit(tool, action, risk, confirmed=confirmed, status=str(result["status"]))
        return result

    def _audit(self, tool: str, action: str, risk: str, *, confirmed: bool, status: str) -> None:
        try:
            self.repository.log_tool_call(
                tool=tool, action=action, risk=risk, confirmed=confirmed, status=status
            )
        except Exception:
            # The action may already have run, so report the logging failure separately.
            logger.exception("Could not write tool audit entry for %s %s", tool, action)
