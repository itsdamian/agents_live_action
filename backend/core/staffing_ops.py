"""What the staffing graph does to the outside world, on the running factory (Task 39)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from core.staffing_graph import ApplyRefused
from core.staffing_scan import scan_project

if TYPE_CHECKING:
    from core.runtime import FactoryRuntime


class RuntimeStaffingOps:
    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    async def scan(self, project_id: str) -> dict:
        return await asyncio.to_thread(scan_project, self._runtime.project_path(project_id))

    def uses_mock(self, project_id: str) -> bool:
        return self._runtime.project_llm_client(project_id).is_mock

    async def ask(self, project_id: str, proposal_id: str, system: str, prompt: str) -> str:
        if self._runtime.is_budget_paused(project_id):  # the limit was reached by an earlier call
            raise RuntimeError("the budget is paused")
        # A client of its own: several documents are summarised at once and ``last_usage`` belongs to
        # the client's latest call.
        client = self._runtime.project_llm_client(project_id)
        try:
            return await asyncio.to_thread(client.call, prompt, system)
        finally:
            if client.last_usage is not None:  # also when the answer was refused or cut off: it was billed
                await self._runtime.usage_tracker.arecord(
                    project_id, f"staffing-{proposal_id}", client.provider, client.model,
                    client.last_usage.input_tokens, client.last_usage.output_tokens)

    def custom_agents(self, project_id: str) -> dict[str, dict]:
        return self._runtime.custom_agents(project_id)

    def seats(self, project_id: str) -> list[str]:
        return self._runtime.default_seats(project_id)

    async def is_applied(self, project_id: str, proposal: dict) -> bool:
        return await self._runtime.staffing_applied(project_id, proposal["seats"])

    async def apply(self, project_id: str, proposal: dict) -> str:
        from core.runtime import LineupRequestError

        try:
            return await self._runtime.apply_staffing(project_id, proposal["seats"])
        except LineupRequestError as exc:
            raise ApplyRefused(exc.errors or [{"field": "", "message": exc.detail}]) from None

    async def progress(self, project_id: str, proposal_id: str, phase: str) -> None:
        """Events are the service's business."""
