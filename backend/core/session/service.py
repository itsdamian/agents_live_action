"""What all session lines share: whether sessions can run here, where a session runs, and that nothing of
them is left behind (plan S1, S11)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import httpx

import config
from core.execution.runner_client import Runner
from core.execution.settings import ExecutionSettings
from core.session.fake import FakeSession
from core.session.remote import RemoteSession, Service
from core.session.space import SessionSpace, SpaceError
from core.stores import SessionRecord, SessionRepository
from models.task import Task

logger = logging.getLogger(__name__)

MOCK_MODEL = "mock"  # of a line without a model of its own, in a project that is set to Mock
NOT_TAKEN_UP = "後端重新啟動後沒有接續"


class SessionService:
    def __init__(self, repo: SessionRepository, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.repo = repo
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

    async def close_lost(self, project_id: str, taken_up: set[str]) -> None:
        """After a restart: the sessions of this project that no line goes on with are over."""

        for record in await self.repo.list_open(project_id):
            if record.id not in taken_up:
                await self.repo.update(record.id, status="failed", error=NOT_TAKEN_UP)

    async def sweep(self, projects: Callable[[], Awaitable[list[str]]]) -> list[str]:
        """Remove what the runner and the gateway have of sessions that are over or unknown. They are asked
        first: a session has its row before it has anything there, so a new one is never taken for a lost one."""

        if config.is_force_mock() or not self._remote:
            return []
        there: set[str] = set()
        for service, path in ((self._runner, "/v1/sessions"), (self._gateway, "/sessions")):
            there |= set((await service.ask("GET", path, patience=10)).json())
        known = {r.id for p in await projects() for r in await self.repo.list_open(p)} if there else set()
        lost = sorted(there - known)
        for id in lost:
            # The token first, as in RemoteSession.close.
            for service, path in ((self._gateway, f"/sessions/{id}/token"), (self._runner, f"/v1/sessions/{id}"),
                                  (self._gateway, f"/sessions/{id}")):
                try:
                    await service.ask("DELETE", path, ok=(404,), patience=10, timeout=60)
                except SpaceError as e:
                    logger.warning("session %s: not everything was removed: %s", id, e)
        if lost:
            logger.warning("Removed what was left of %d session(s): %s", len(lost), ", ".join(lost))
        return lost
