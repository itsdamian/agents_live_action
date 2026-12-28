"""One budget guard per project (live-action-hud plan 10.2, E-g; Task 46).

Several lines of a project spend at the same time, but the budget is the project's: the first line
that sees the ceiling crossed pauses the whole project (sticky, until the budget is reset) and is the
only one told to send the critical ``devops:alert``; every other line, then or later, just sees the
pause. In-process: the lines of a project run on one event loop, and the transition happens without
an ``await`` under a lock, so two lines crossing the ceiling at once still give one alert.
"""

from __future__ import annotations

import threading

from core.usage_tracker import BudgetStatus, UsageTracker


class ProjectBudgetGuard:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = False

    @property
    def paused(self) -> bool:
        return self._paused

    @paused.setter
    def paused(self, value: bool) -> None:
        with self._lock:
            self._paused = bool(value)

    def trip(self, tracker: UsageTracker | None, project_id: str) -> BudgetStatus | None:
        """Pause the project if its budget is crossed. Returns the status only to the one caller that
        made the transition (it sends the alert); ``None`` to everyone else."""

        if tracker is None:
            return None
        with self._lock:
            if self._paused:
                return None
            status = tracker.budget_status(project_id)
            if not status.exceeded:
                return None
            self._paused = True
            return status
