"""Daily request cap circuit breaker for Vertex AI calls."""

from __future__ import annotations

from backend.db.repository import JarvisRepository


class DailyCapExceededError(RuntimeError):
    """Raised when today's Vertex AI call count reaches VERTEX_DAILY_CAP."""


class DailyCircuitBreaker:
    """Enforces a local daily Vertex AI request limit backed by SQLite `cost_ledger`."""

    def __init__(self, repository: JarvisRepository, daily_cap: int = 100) -> None:
        if daily_cap < 0:
            raise ValueError("daily_cap cannot be negative")
        self.repository = repository
        self.daily_cap = daily_cap

    def current_usage(self) -> int:
        """Return today's local-calendar-day count of Vertex AI calls."""
        return self.repository.get_daily_vertex_call_count()

    def remaining(self) -> int:
        """Return remaining Vertex AI calls allowed today."""
        return max(0, self.daily_cap - self.current_usage())

    def check_allowed(self) -> tuple[int, int]:
        """Verify daily cap has not been reached; returns `(used_today, daily_cap)`."""
        used_today = self.current_usage()
        if used_today >= self.daily_cap:
            raise DailyCapExceededError(
                f"Daily Vertex AI cap reached ({used_today}/{self.daily_cap} calls today). "
                "Increase VERTEX_DAILY_CAP in .env or wait until tomorrow."
            )
        return (used_today, self.daily_cap)
