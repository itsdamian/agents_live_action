"""What all session lines share: whether sessions can run here, where a session runs, and that nothing of
them is left behind (plan S1, S11)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx

import config
from core.execution.runner_client import Runner
from core.execution.settings import ExecutionSettings
from core.session.changes import ChangeStore
from core.session.fake import FakeSession
from core.session.orchestrator import count, save_costs
from core.session.remote import RemoteSession, Service, read_account
from core.session.space import SessionSpace, SpaceError
from core.stores import RunRepository, SessionRecord, SessionRepository
from core.usage_tracker import UsageTracker
from models.task import Task

logger = logging.getLogger(__name__)

MOCK_MODEL = "mock"  # of a line without a model of its own, in a project that is set to Mock
NOT_TAKEN_UP = "後端重新啟動後沒有接續"


class SessionService:
    def __init__(self, repo: SessionRepository, data: Path, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.repo = repo
        self.changes = ChangeStore(data)
        self._client = httpx.AsyncClient(timeout=30, transport=transport)
        self._runner = Service("runner", config.get_runner_url(), config.get_runner_token_file(), self._client)
        self._gateway = Service("gateway", config.get_gateway_url(), config.get_gateway_secret_file(), self._client)
        self._remote = bool(config.get_runner_mode() == "remote" and self._runner.url and self._gateway.url)
        self._reason: str | None = "還沒有檢查 gateway 的狀態"

    async def close(self) -> None:
        await self._client.aclose()

    def status(self) -> dict:
        """``{"mode": "off" | "fake" | "remote", "ok", "reason"}`` for ``/api/health``; the reason is for the user."""

        if config.is_force_mock():
            return {"mode": "fake", "ok": True, "reason": None}
        if not self._remote:
            return {"mode": "off", "ok": False, "reason": "需要 runner 和 gateway，請用 compose.runner.yml 啟動"}
        return {"mode": "remote", "ok": self._reason is None, "reason": self._reason}

    async def probe(self) -> None:
        if config.is_force_mock() or not self._remote:
            return
        try:
            await self._runner.ask("GET", "/health", patience=0, timeout=5)
            health = (await self._gateway.ask("GET", "/health", patience=0, timeout=5)).json()
            self._reason = None if health["has_key"] else "gateway 沒有 Anthropic 的 API 金鑰"
        except SpaceError as e:
            self._reason = str(e)

    def space(self, task: Task, record: SessionRecord, project, execution: ExecutionSettings,
              sandbox: Runner | None) -> SessionSpace:
        if config.is_force_mock() or record.settings["model"] == MOCK_MODEL:
            return FakeSession(task, record)
        status = self.status()
        if status["mode"] == "off":
            raise SpaceError(status["reason"])
        return RemoteSession(task, record, project, runner=self._runner, gateway=self._gateway, sandbox=sandbox,
                             execution=execution)

    async def recover(self, project_id: str, project: Path) -> None:
        """After a restart, before any task goes on: a write that was cut off is undone and asked for again."""

        for id in await asyncio.to_thread(self.changes.recover, project_id, project):
            record = await self.repo.get(id)
            if record is not None and record.status == "writing":
                await self.repo.update(id, status="awaiting_approval")

    async def close_lost(self, project_id: str, taken_up: set[str]) -> None:
        """After a restart: the sessions of this project that no line goes on with are over. What they cost is
        counted by :meth:`sweep`."""

        for record in await self.repo.list_open(project_id):
            if record.id in taken_up:
                continue
            for row in await self.repo.list_agents(record.id):
                if row.status == "working":
                    await self.repo.save_agent(replace(row, status="stopped", ended_at=datetime.now()))
            # Written, and the task was done: only this last note was missing.
            written = record.status == "writing" and await asyncio.to_thread(
                self.changes.state, project_id, record.id) == "applied"
            over = {"status": "done"} if written else {"status": "failed", "error": NOT_TAKEN_UP}
            await self.repo.update(record.id, **over)

    async def sweep(self, in_use: Callable[[], Awaitable[set[str]]], tracker: UsageTracker,
                    runs: RunRepository | None = None) -> list[str]:
        """Remove what the runner and the gateway have of sessions that are over or unknown, after counting
        what they cost. They are asked first: a session has its row before it has anything there, so a new one
        is never taken for a lost one."""

        if config.is_force_mock() or not self._remote:
            return []
        there: set[str] = set()
        for service, path in ((self._runner, "/v1/sessions"), (self._gateway, "/sessions")):
            there |= set((await service.ask("GET", path, patience=10)).json())
        lost = sorted(there - await in_use()) if there else []
        for id in lost:
            try:
                # The token first, as in RemoteSession.close.
                await self._gateway.ask("DELETE", f"/sessions/{id}/token", ok=(404,), patience=10)
                await self._runner.ask("DELETE", f"/v1/sessions/{id}", ok=(404,), patience=10, timeout=60)
                if await self._settle(id, tracker, runs):
                    await self._gateway.ask("DELETE", f"/sessions/{id}", ok=(404,), patience=10)
            except SpaceError as e:
                logger.warning("session %s: not everything was removed: %s", id, e)
        if lost:
            logger.warning("Removed what was left of %d session(s): %s", len(lost), ", ".join(lost))
        return lost

    async def _settle(self, id: str, tracker: UsageTracker, runs: RunRepository | None) -> bool:
        """Count what a lost session cost. ``False``: a request has not ended, so ask again next time."""

        record = await self.repo.get(id)
        reply = await self._gateway.ask("GET", f"/sessions/{id}", ok=(404,), patience=10)
        if record is None or reply.status_code == 404:
            return True
        account = read_account(reply.json())
        if account.active:
            return False
        await count(tracker, record, account)
        await self.repo.update(id, cost_usd=account.cost_usd)
        await save_costs(self.repo, record, account)
        if runs is not None and record.run_id is not None:
            await runs.update_totals(
                record.run_id, cost_usd=account.cost_usd, input_tokens=sum(u.input_tokens for u in account.models.values()),
                output_tokens=sum(u.output_tokens for u in account.models.values()))
        return True
