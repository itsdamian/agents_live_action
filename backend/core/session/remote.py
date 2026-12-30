"""A real session: its containers at the runner, its account at the gateway (plan S3, S5, S7, S8).

The calls wait out a restart of either service. What the session itself says decides nothing here: exit
codes come from Docker through the runner, the cost from the gateway, the test result from a sandbox the
session never saw.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import TypeVar

import httpx

from agents.run_agent import RunAgent
from core.execution.languages import PYTHON_IMAGE
from core.execution.runner_client import Runner
from core.execution.settings import ExecutionSettings
from core.execution.workspace import WorkspaceError, build_tar, collect_project_files
from core.llm_client import ANTHROPIC_MODELS
from core.session.export import SYSTEM_FILES, Export, read_export
from core.session.space import Account, Check, SpaceError, TurnEnd, TurnSpec, Use
from core.stores import SessionRecord
from core.usage_tracker import session_rates
from models.task import Task

logger = logging.getLogger(__name__)
T = TypeVar("T")

PATIENCE_S = 120  # how long a service may be away
QUEUE_S = 900  # how long a turn waits for a free place, like the execution station
RETRY_S = 2.0
TRIES = 3  # when the runner goes away while files are read or tested
STOP_PATIENCE_S = 5
CLI_SHARE = 0.9  # the CLI is told less than the gateway allows, so the lead can still end properly


class _Away(SpaceError):
    """The runner broke off; asking again may help."""


class Service:
    """The runner or the gateway: an address and the file with the secret it shares with the backend."""

    def __init__(self, name: str, url: str, secret_file: str, client: httpx.AsyncClient) -> None:
        self.name, self.url, self._secret_file, self.client = name, url.rstrip("/"), secret_file, client

    def headers(self) -> dict[str, str]:
        try:
            return {"Authorization": f"Bearer {Path(self._secret_file).read_text().strip()}"}
        except OSError as e:
            raise SpaceError(f"讀不到 {self.name} 的密鑰檔") from e

    async def ask(self, method: str, path: str, *, patience: float = PATIENCE_S, ok: tuple[int, ...] = (),
                  unless: Callable[[], bool] = lambda: False, **kwargs) -> httpx.Response:
        """Asked again while the service is away (no answer, 502-504) and not ``unless``; ``ok`` names error
        codes to return."""

        loop = asyncio.get_running_loop()
        until = loop.time() + patience
        while True:
            try:
                reply = await self.client.request(method, self.url + path, headers=self.headers(), **kwargs)
                if reply.status_code < 400 or reply.status_code in ok:
                    return reply
                what = f"HTTP {reply.status_code}：{_detail(reply)}"
                if reply.status_code not in (502, 503, 504):
                    raise SpaceError(f"{self.name} 拒絕了請求（{what}）")
            except httpx.TransportError as e:
                what = type(e).__name__
            if loop.time() >= until or unless():
                raise SpaceError(f"{self.name} 無法使用（{what}）")
            await asyncio.sleep(RETRY_S)


def _detail(reply: httpx.Response) -> str:
    try:
        return str(reply.json()["detail"])[:200]
    except (ValueError, KeyError, TypeError):
        return reply.text[:200]


def read_account(given: dict) -> Account:
    return Account(
        given["spent_usd"], given["active"],
        {k: Use(v["input"], v["output"], v["cost"]) for k, v in given["by_model"].items()},
        {k: Use(v["input"] + v["cache_read"] + v["cache_write_5m"] + v["cache_write_1h"], v["output"], v["cost"])
         for k, v in given["agents"].items()})


class RemoteSession:
    def __init__(self, task: Task, record: SessionRecord, project: Path, *, runner: Service, gateway: Service,
                 sandbox: Runner | None, execution: ExecutionSettings) -> None:
        self._task, self._record, self._project = task, record, project
        self._runner, self._gateway, self._sandbox, self._execution = runner, gateway, sandbox, execution
        self._path = f"/v1/sessions/{record.id}"
        self._account = f"/sessions/{record.id}"
        self._budget = record.budget_usd
        self._halted = False

    @property
    def commands(self) -> list[list[str]]:
        return [c.argv for c in self._execution.commands] if self._execution.enabled else []

    @property
    def exclude(self) -> list[str]:
        return self._execution.exclude

    async def limit(self, budget_usd: float) -> None:
        self._budget = budget_usd
        await self._gateway.ask("PUT", self._account, json={
            "models": {m: session_rates(m) for m in ANTHROPIC_MODELS}, "budget_usd": budget_usd,
            "max_parallel": self._record.settings["max_concurrent"] + 1})

    async def open(self, files: dict[str, bytes]) -> None:
        await self.limit(self._record.budget_usd)
        # 409: an earlier try got through and only its answer was lost.
        await self._runner.ask("PUT", self._path, files={"files": ("project.tar", build_tar(files), "application/x-tar")},
                               ok=(409,), timeout=60)

    async def start(self, n: int, spec: TurnSpec) -> None:
        settings = self._record.settings
        token = (await self._gateway.ask("POST", f"{self._account}/token")).json()["token"]
        turn = {
            "image": self._execution.image or PYTHON_IMAGE, "env": self._execution.env, "prompt": spec.prompt,
            "system": spec.system, "agents": spec.agents, "token": token, "model": settings["model"],
            "claude_session": str(uuid.UUID(self._record.id)), "resume": n > 1, "timeout_s": spec.timeout_s,
            "budget_usd": max(0.01, (self._budget - (await self.account()).cost_usd) * CLI_SHARE),
            "max_concurrent": settings["max_concurrent"], "max_total": settings["max_total"],
        }
        # The image may have to be pulled first, hence the long wait for an answer.
        reply = await self._runner.ask("POST", f"{self._path}/turns/{n}", json=turn, patience=QUEUE_S, ok=(409,), timeout=600,
                                       unless=lambda: self._halted)
        if reply.status_code == 409 and (await self._status(n)) is None:
            raise SpaceError(f"runner 拒絕了請求（{_detail(reply)}）")
        if self._halted:  # stopped while it started
            await self.halt()

    async def has(self, n: int) -> bool:
        return await self._status(n) is not None

    async def halt(self) -> None:
        self._halted = True
        try:
            await self._gateway.ask("DELETE", f"{self._account}/token", ok=(404,), patience=STOP_PATIENCE_S)
        except SpaceError as e:  # without the gateway nothing can be spent, and soon nobody has the token
            logger.warning("session %s: its token is not revoked yet: %s", self._record.id, e)
        await self._runner.ask("POST", f"{self._path}/stop", ok=(404,), timeout=60)

    async def _status(self, n: int) -> dict | None:
        reply = await self._runner.ask("GET", f"{self._path}/turns/{n}", ok=(404,), timeout=60)
        return None if reply.status_code == 404 else reply.json()

    async def output(self, n: int, offset: int) -> AsyncIterator[bytes]:
        while True:
            whole = False
            try:
                async with self._runner.client.stream(
                    "GET", f"{self._runner.url}{self._path}/turns/{n}/output", params={"offset": offset},
                    headers=self._runner.headers(), timeout=httpx.Timeout(60, connect=5),
                ) as reply:
                    if reply.status_code == 200:
                        async for chunk in reply.aiter_bytes():
                            offset += len(chunk)
                            yield chunk
                        whole = True
            except httpx.TransportError:  # a restart, or a minute of silence: go on from ``offset``
                pass
            status = await self._status(n)
            if status is None:
                raise SpaceError("session 的容器不見了")
            if status["state"] != "running" and whole:
                return
            await asyncio.sleep(0 if whole else 0.5)

    async def end_of(self, n: int) -> TurnEnd:
        status = await self._status(n)
        if status is None or status["state"] == "running":
            raise SpaceError("session 的容器不見了" if status is None else "session 還沒有結束")
        return TurnEnd(status["exit_code"], status["timed_out"], status["out_of_memory"], status["stderr"])

    async def account(self) -> Account:
        # Once stopped, a gateway that is away does not keep the line: the sweep counts the cost later.
        return read_account((await self._gateway.ask("GET", self._account, unless=lambda: self._halted)).json())

    async def result(self, base: dict[str, bytes]) -> Export:
        return await self._patiently(self._files)

    async def _patiently(self, work: Callable[[], Awaitable[T]]) -> T:
        """Again when the runner went away meanwhile, after waiting until it is back."""

        for left in reversed(range(TRIES)):
            try:
                return await work()
            except _Away:
                if not left or self._halted:
                    raise
                await self._runner.ask("GET", "/health", unless=lambda: self._halted)
                if self._halted:
                    raise
        raise AssertionError

    async def _files(self) -> Export:
        with tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024) as kept:
            try:
                async with self._runner.client.stream("GET", f"{self._runner.url}{self._path}/files",
                                                      headers=self._runner.headers(), timeout=60) as reply:
                    if reply.status_code != 200:
                        raise SpaceError(f"runner 無法交回檔案（HTTP {reply.status_code}）")
                    async for chunk in reply.aiter_bytes():
                        await asyncio.to_thread(kept.write, chunk)
            except httpx.TransportError as e:
                raise _Away("讀取 session 的檔案時中斷；檔案可能太大") from e
            kept.seek(0)
            try:
                return await asyncio.to_thread(read_export, kept, self._execution.exclude)
            except WorkspaceError as e:
                raise SpaceError(str(e)) from e

    async def _test(self, files: dict[str, bytes]) -> dict:
        agent = RunAgent("session_tests", self._execution, self._sandbox)
        result = await asyncio.to_thread(agent.run, self._task, {"files": files}, self._project)
        if not result.success:
            raise (_Away if result.meta.get("runner_away") else SpaceError)(f"系統測試無法執行：{result.error}")
        return result.meta

    async def check(self, n: int, files: dict[str, bytes]) -> Check:
        if not self.commands:
            return Check(None)
        try:
            before = await asyncio.to_thread(collect_project_files, self._project, self.exclude)
        except WorkspaceError as e:
            raise SpaceError(str(e)) from e
        # The platform's own files as they are, not as the session would like them.
        files = files | {p: data for p, data in before.items() if p.casefold() in SYSTEM_FILES}
        meta = await self._patiently(lambda: self._test(files))
        return Check(meta["passed"], meta["feedback"], report=meta["report_full"], commands=meta["commands"], files=meta["files"])

    async def notes(self) -> bytes | None:
        reply = await self._runner.ask("GET", f"{self._path}/notes", ok=(404,), patience=10)
        return reply.content if reply.status_code == 200 else None

    async def close(self) -> None:
        """The token first: from then on nothing can cost money, whatever fails afterwards."""

        problems = []
        steps: list[Callable[[], Awaitable[object]]] = [
            lambda: self._gateway.ask("DELETE", f"{self._account}/token", ok=(404,), patience=10),
            lambda: self._runner.ask("DELETE", self._path, ok=(404,), patience=10, timeout=60),
            lambda: self._gateway.ask("DELETE", self._account, ok=(404,), patience=10),
        ]
        for step in steps:
            try:
                await step()
            except SpaceError as e:
                problems.append(str(e))
        if problems:
            logger.warning("session %s: not everything was removed: %s", self._record.id, "; ".join(problems))
