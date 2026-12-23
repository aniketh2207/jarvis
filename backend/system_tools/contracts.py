"""Shared strict JSON envelope contract and Python-enforced confirmation gate."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

ToolStatus = Literal["ok", "error", "unsupported", "needs_confirmation"]
ALLOWED_STATUSES = frozenset({"ok", "error", "unsupported", "needs_confirmation"})


def make_result(
    status: ToolStatus,
    action: str,
    message: str,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a strict Zero-Silent-Fails JSON envelope for every local system tool."""
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid tool status: {status!r}")
    if not action or not isinstance(action, str):
        raise ValueError("Tool action must be a non-empty string")
    if not message or not isinstance(message, str):
        raise ValueError("Tool message must be a non-empty string")
    return {
        "status": status,
        "action": action,
        "message": message,
        "data": dict(data) if data is not None else {},
    }


@dataclass
class PendingConfirmation:
    """Represents a destructive action awaiting explicit user voice/CLI confirmation."""

    tool_name: str
    action: str
    kwargs: dict[str, Any]
    prompt_message: str
    risk_action: str | None = None  # Registry name when it differs from `action`
    created_at: float = field(default_factory=time.monotonic)


class ConfirmationGate:
    """Python-only confirmation state that cannot be overridden by LLM tool arguments."""

    def __init__(self, ttl_seconds: float = 30.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._pending: PendingConfirmation | None = None

    def set_pending(
        self,
        *,
        tool_name: str,
        action: str,
        kwargs: dict[str, Any],
        prompt_message: str,
        risk_action: str | None = None,
    ) -> PendingConfirmation:
        pending = PendingConfirmation(
            tool_name=tool_name,
            action=action,
            kwargs=dict(kwargs),
            prompt_message=prompt_message,
            risk_action=risk_action,
        )
        self._pending = pending
        return pending

    def get_active(self) -> PendingConfirmation | None:
        if self._pending is None:
            return None
        if (time.monotonic() - self._pending.created_at) > self.ttl_seconds:
            self._pending = None
            return None
        return self._pending

    def pop_active(self) -> PendingConfirmation | None:
        pending = self.get_active()
        self._pending = None
        return pending

    def clear(self) -> None:
        self._pending = None
