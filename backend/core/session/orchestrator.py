"""A line whose tasks are each one Claude Code session (specs/claude-session-lines, plan S7, S10).

Queue, rules, gate, counters and events are those of :class:`PipelineOrchestrator`; only the work on a
task is different: turns of the session, the system's own test after each, and always the gate.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from core.pipeline import EVENT_AGENT_PHASE, EVENT_RUN_EXECUTED, EVENT_STATION_UPDATE, PipelineOrchestrator
from core.session import prompts
from core.session.events import OutputReader, SessionEvent
from core.session.secrets import hide
from core.session.space import Check, SessionSpace, SpaceError, SpaceFactory, TurnSpec
from core.stores import SessionAgentRecord, SessionRecord, SessionRepository
from models.lineup import Lineup
from models.session_line import LEAD_ID, session_lineup, session_settings
from models.task import Approval, Task

logger = logging.getLogger(__name__)

# Live channel only: what the subagents of the task are doing, and what it has cost.
EVENT_SESSION_AGENT = "session:agent"
EVENT_SESSION_USAGE = "session:usage"
TICK_S = 0.2
USAGE_EVERY = 10  # ticks
REASON_TESTS = "系統測試沒有通過，已達修正次數上限"


class SessionOrchestrator(PipelineOrchestrator):
    """Args beyond those of :class:`PipelineOrchestrator`:

    settings: the line's session settings as stored (``None``: all defaults).
    sessions: where the sessions are kept.
    space: makes the place a session runs in.
    default_model: the model of a line that names none.
    roles: the project's own agents, for ``--agents``.
    run_id: the id of the task's open run in the history.
    """

    def __init__(
        self,
        project_id: str,
        project_path: str | Path,
        *,
        pipeline_id: str,
        settings: dict | None,
        sessions: SessionRepository,
        space: SpaceFactory,
        default_model: str,
        roles: Callable[[], Awaitable[dict[str, dict]]] | None = None,
        run_id: Callable[[str], Awaitable[int | None]] | None = None,
        **kwargs,
    ) -> None:
        self.settings = session_settings(settings)
        self._sessions = sessions
        self._space = space
        self._default_model = default_model
        self._roles = roles
        self._run_id = run_id
        super().__init__(
            project_id, project_path, None, None, None, engine="legacy",  # no graph is built
            lineup=session_lineup(pipeline_id, self.settings),
            extra_agents={LEAD_ID: SimpleNamespace(name=LEAD_ID)}, **kwargs)
        self.engine = "session"

    def _accepted(self, lineup: Lineup) -> Lineup:
        return lineup

    def use_checkpointer(self, checkpointer) -> None:
        """Nothing to keep there: the session's state is in its record and its container."""

    def _gate_approval(self, task: Task) -> str:
        return Approval.AFTER_QA.value  # always asked, whatever the task says

    # -- one task ---------------------------------------------------------------------------------
    async def _run_engine(self, task: Task, pid: str) -> Task:
        await self._start_task(task)
        settings = {**self.settings, "model": self.settings["model"] or self._default_model}
        record = SessionRecord(
            id=uuid.uuid4().hex, project_id=self.project_id, task_id=task.id, pipeline_id=pid, status="working",
            budget_usd=settings["budget_usd"], settings=settings,
            run_id=await self._run_id(task.id) if self._run_id else None)
        await self._sessions.create(record)
        space = self._space(task, record)
        try:
            await space.open()
            failed = await self._work(task, record, space)
        except SpaceError as e:
            failed = str(e)
        except Exception:
            await self._over(record, space, "failed", "系統內部錯誤")
            raise  # the worker fails the task
        # Cancelled (the backend stops): neither; the session is found again after the restart.
        if failed is not None:
            await self._over(record, space, "failed", failed)
            return await self._fail_task(task, failed)
        await self._over(record, space, "done")
        return await self._complete_task(task, [])

    async def _over(self, record: SessionRecord, space: SessionSpace, status: str, error: str | None = None) -> None:
        try:
            await space.close()
        except Exception:  # noqa: BLE001 - the task has ended all the same
            logger.exception("Could not remove the space of session %s", record.id)
        await self._sessions.update(record.id, status=status, error=error)

    async def _work(self, task: Task, record: SessionRecord, space: SessionSpace) -> str | None:
        """Turns until the user approves (``None``) or it can not go on (the reason)."""

        prompt, n, asked = prompts.task_prompt(task), 0, 0
        left = limit = record.settings["timeout_min"] * 60  # working time until the user is asked
        clock = asyncio.get_running_loop().time
        while True:
            n += 1
            if left < 1:
                return self._too_long(record)
            began = clock()
            await self._sessions.update(record.id, status="working", turn=n, output_offset=0)
            if problem := await self._turn(task, record, space, n, prompt, max(1, int(left))):
                return problem
            await self._sessions.update(record.id, status="testing")
            left -= clock() - began
            check = await space.check(n)
            await self._report(task, check, n - asked)
            await self._sessions.update(record.id, tests_passed=check.passed)
            if check.passed is False:
                task.rework_count += 1
                if self._task_repo is not None:
                    await self._task_repo.set_rework_count(self.project_id, task.id, task.rework_count)
                if task.rework_count > task.max_reworks:
                    return REASON_TESTS
                await self._again(task)
                prompt = prompts.tests_failed_prompt(check.feedback)
                continue
            await self._sessions.update(record.id, status="awaiting_approval")
            decision, note = await self._await_approval(task, LEAD_ID)
            if decision == "approve":
                return None
            left, asked = limit, n
            await self._again(task)  # the user's wish: not counted against ``max_reworks``
            prompt = prompts.rework_prompt(note)

    @staticmethod
    def _too_long(record: SessionRecord) -> str:
        return f"時間達到上限（{record.settings['timeout_min']} 分鐘）"

    async def _report(self, task: Task, check: Check, attempt: int) -> None:
        """The system's test, in the history and to the screens as the execution station's runs are."""

        if check.passed is None:
            return
        paths = await self._persist_deliverable(task, LEAD_ID, check.report, name_suffix="_tests")
        await self._emit(EVENT_RUN_EXECUTED, {
            "task_id": task.id, "station": LEAD_ID, "attempt": attempt, "passed": check.passed, "files": check.files,
            "rejected_paths": [], "commands": check.commands, "report_path": paths[0] if paths else None})

    async def _again(self, task: Task) -> None:
        await self._emit(EVENT_STATION_UPDATE, {"station": LEAD_ID, "status": "rework", "task": self._task_summary(task)})

    # -- one turn ---------------------------------------------------------------------------------
    async def _turn(self, task: Task, record: SessionRecord, space: SessionSpace, n: int, prompt: str,
                    timeout_s: int) -> str | None:
        self._set_station(LEAD_ID, "working", task)
        await self._emit(EVENT_STATION_UPDATE, {"station": LEAD_ID, "status": "working", "task": self._task_summary(task)})
        started = asyncio.get_running_loop().time()
        await space.start(n, TurnSpec(
            prompt, await self._system(record, space), timeout_s, await self._roles() if self._roles else {}))
        watch = _Watch(self, task, record, space)
        ticker = asyncio.create_task(watch.tick())
        try:
            async for chunk in space.output(n, 0):
                await watch.feed(chunk)
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
        end = await space.end_of(n)
        cost = await watch.finish()
        await self._persist_deliverable(task, LEAD_ID, "\n\n".join(watch.said) or None)

        problem = None
        if end.exit_code != 0 or not watch.ok:
            if cost >= record.budget_usd:
                problem = f"費用達到上限（${record.budget_usd:g}）"
            elif end.timed_out:
                problem = self._too_long(record)
            elif end.out_of_memory:
                problem = "記憶體不足"
            else:
                detail = " ".join(hide(end.stderr.strip() or watch.result).split())[-200:]
                problem = "Claude Code 沒有正常結束" + (f"：{detail}" if detail else "")
        self._set_station(LEAD_ID, "idle", None)
        await self._emit(EVENT_STATION_UPDATE, {
            "station": LEAD_ID, "status": "error" if problem else "done", "task": self._task_summary(task),
            "success": problem is None, "error": problem,
            "execution_time": asyncio.get_running_loop().time() - started,
        })
        return problem

    async def _system(self, record: SessionRecord, space: SessionSpace) -> str:
        return prompts.system_prompt(record.settings, claude_md=await asyncio.to_thread(_claude_md, self.project_path),
                                     notes=record.notes, commands=space.commands)


def _claude_md(project: Path) -> str:
    path = project / "CLAUDE.md"
    if path.is_symlink() or not path.is_file():  # a link could lead out of the project
        return ""
    with path.open("rb") as f:
        return f.read(prompts.CLAUDE_MD_MAX + 1).decode("utf-8", "replace")


class _Watch:
    """Turns the output of one turn into events and rows. What an agent does goes out at most once per
    ``TICK_S``: only its latest action counts."""

    def __init__(self, line: SessionOrchestrator, task: Task, record: SessionRecord, space: SessionSpace) -> None:
        self._line, self._task, self._record, self._space = line, task, record, space
        self._reader = OutputReader()
        self._doing: dict[str | None, str] = {}
        self._open: dict[str, SessionAgentRecord] = {}
        self._stored = 0
        self._cost = -1.0
        self.said: list[str] = []
        self.result = ""
        self.ok = False  # until a result says so

    async def feed(self, chunk: bytes) -> None:
        for event in self._reader.feed(chunk):
            await self._handle(event)

    async def _handle(self, e: SessionEvent) -> None:
        if e.kind == "action":
            self._doing[e.agent] = e.text
        elif e.kind == "text" and e.agent is None:
            self.said.append(e.text)
            self._doing[None] = " ".join(e.text.split())[:120]
        elif e.kind == "started":
            row = SessionAgentRecord(self._record.id, e.agent, e.name, "working", datetime.now(), role=e.role)
            self._open[e.agent] = row
            await self._line._sessions.save_agent(row)
            await self._send(row)
        elif e.kind == "ended" and e.agent in self._open:
            await self._end(e.agent, "done" if e.ok else "failed", e.text)
        elif e.kind == "result":  # the last one counts: the lead goes on when a subagent reports later
            self.result, self.ok = e.text, e.ok

    async def _end(self, agent: str, status: str, summary: str = "") -> None:
        await self._flush()
        row = self._open.pop(agent)
        row = SessionAgentRecord(row.session_id, row.id, row.name, status, row.started_at, role=row.role,
                                 summary=summary, ended_at=datetime.now())
        await self._line._sessions.save_agent(row)
        await self._send(row)

    async def _send(self, row: SessionAgentRecord, action: str = "") -> None:
        await self._line._emit_live(EVENT_SESSION_AGENT, {
            "task_id": self._task.id, "session_id": row.session_id, "agent_id": row.id, "name": row.name, "role": row.role,
            "status": row.status, "action": action, "summary": row.summary[:300],
        })

    async def _flush(self) -> None:
        doing, self._doing = self._doing, {}
        for agent, action in doing.items():
            if agent is None:
                await self._line._emit_live(EVENT_AGENT_PHASE, {
                    "task_id": self._task.id, "station": LEAD_ID, "step": 2, "of": 3, "phase": "thinking", "text": action,
                    "passed": None, "rework_target": None})
            elif agent in self._open:
                await self._send(self._open[agent], action)
        if self._reader.offset != self._stored:
            self._stored = self._reader.offset
            await self._line._sessions.update(self._record.id, output_offset=self._stored)

    async def _usage(self) -> float:
        cost = await self._space.spent()
        if cost != self._cost:
            self._cost = cost
            await self._line._sessions.update(self._record.id, cost_usd=cost)
            await self._line._emit_live(EVENT_SESSION_USAGE, {
                "task_id": self._task.id, "session_id": self._record.id, "cost_usd": cost, "budget_usd": self._record.budget_usd})
        return cost

    async def tick(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(TICK_S)
            n += 1
            try:
                await self._flush()
                if n % USAGE_EVERY == 0:
                    await self._usage()
            except Exception:  # noqa: BLE001 - only the display; ``finish`` settles it
                logger.warning("session %s: update failed", self._record.id, exc_info=True)

    async def finish(self) -> float:
        for agent in list(self._open):  # stopped along with the session
            await self._end(agent, "stopped")
        await self._flush()
        return await self._usage()
