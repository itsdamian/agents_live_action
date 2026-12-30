"""A line whose tasks are each one Claude Code session (specs/claude-session-lines, plan S7, S10).

Queue, rules, gate, counters and events are those of :class:`PipelineOrchestrator`; only the work on a
task is different: turns of the session, the system's own test after each, and always the gate.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from core.execution.workspace import WorkspaceError, collect_project_files
from core.pipeline import EVENT_AGENT_PHASE, EVENT_RUN_EXECUTED, EVENT_STATION_UPDATE, PipelineOrchestrator
from core.session import prompts
from core.session.changes import ChangesError, ChangeStore, Outdated, compare
from core.session.events import OutputReader, SessionEvent
from core.session.export import STAGE
from core.session.notes import NoteBook, Pick, read_proposals
from core.session.secrets import hide
from core.session.space import Account, Check, SessionSpace, SpaceError, SpaceFactory, TurnSpec, Use
from core.stores import SESSION_OVER, NoteRecord, SessionAgentRecord, SessionRecord, SessionRepository
from core.usage_tracker import UsageRecord, UsageTracker
from models.lineup import Lineup
from models.session_line import LEAD_ID, session_lineup, session_settings
from models.task import Approval, Status, Task

logger = logging.getLogger(__name__)

# Live channel only: what the subagents of the task are doing, and what it has cost.
EVENT_SESSION_AGENT = "session:agent"
EVENT_SESSION_USAGE = "session:usage"
TICK_S = 0.2
USAGE_EVERY = 10  # ticks
SETTLE_S = 60  # how long to wait for the cost of requests that were cut off
MAX_RESUMES = 3
# How a container ends when it is killed from outside: SIGKILL, SIGTERM, or unknown to Docker.
CUT_OFF = (137, 143, 255)
REASON_STOPPED = "使用者中止"
REASON_ABANDONED = "使用者放棄"
KEEP_S = 15  # how long a failed task waits for its unfinished changes
REASON_TESTS = "系統測試沒有通過，已達修正次數上限"


class SessionOrchestrator(PipelineOrchestrator):
    """Args beyond those of :class:`PipelineOrchestrator`:

    settings: the line's session settings as stored (``None``: all defaults).
    sessions: where the sessions are kept.
    space: makes the place a session runs in.
    changes: keeps what a session changed and writes it into the project.
    default_model: the model of a line that names none, asked when a task starts.
    roles: the project's own agents, for ``--agents``.
    run_id: the id of the task's open run in the history.
    notes: the project notes a session starts with, and where its proposals go.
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
        changes: ChangeStore,
        default_model: Callable[[], str],
        roles: Callable[[], Awaitable[dict[str, dict]]] | None = None,
        run_id: Callable[[str], Awaitable[int | None]] | None = None,
        notes: NoteBook | None = None,
        **kwargs,
    ) -> None:
        self.settings = session_settings(settings)
        self._sessions = sessions
        self._space = space
        self._changes = changes
        self._deciding: set[str] = set()  # tasks whose changes are being written right now
        self._raised: dict[str, float] = {}  # by task: the new budget that came with the user's wish
        self._default_model = default_model
        self._roles = roles
        self._run_id = run_id
        self._notes = notes
        self._restored: dict[str, SessionRecord] = {}  # by task: sessions from before the restart
        self._spaces: dict[str, SessionSpace] = {}
        self._stopped: set[str] = set()
        self._asking: set[str] = set()  # tasks whose work is over: it is the user's turn, or they approved
        # The session of the task on the line: what a screen that connects now has missed.
        self.running: dict | None = None
        super().__init__(
            project_id, project_path, None, None, None, engine="legacy",  # no graph is built
            lineup=session_lineup(pipeline_id, self.settings),
            extra_agents={LEAD_ID: SimpleNamespace(name=LEAD_ID)}, **kwargs)
        self.engine = "session"

    def configure(self, settings: dict | None) -> None:
        """New settings; a task that has begun keeps those it started with."""

        self.settings = session_settings(settings)
        self._lines[self.default_pipeline_id] = session_lineup(self.default_pipeline_id, self.settings)

    def view(self) -> dict:
        """What a session line has beyond a line of seats, in the snapshot and in ``pipeline:updated``."""

        return {"mode": "session", "session": dict(self.settings)}

    def now(self) -> dict | None:
        """The session at work or waiting for the user, with the subagents that are at work."""

        return None if self.running is None else {**self.running, "agents": list(self.running["agents"].values())}

    def _pipeline_payload(self, pipeline_id: str, name: str, seats) -> dict:
        return super()._pipeline_payload(pipeline_id, name, seats) | self.view()

    async def _emit_live(self, event: str, data: dict) -> None:
        if self.running is not None and data.get("session_id") == self.running["session_id"]:
            if event == EVENT_SESSION_USAGE:
                self.running["cost_usd"] = data["cost_usd"]
            elif data["status"] == "working":
                self.running["agents"][data["agent_id"]] = {
                    k: data[k] for k in ("agent_id", "name", "role", "status", "action")}
            else:
                self.running["agents"].pop(data["agent_id"], None)
        await super()._emit_live(event, data)

    def _accepted(self, lineup: Lineup) -> Lineup:
        return lineup

    def use_checkpointer(self, checkpointer) -> None:
        """Nothing to keep there: the session's state is in its record and its container."""

    def _gate_approval(self, task: Task) -> str:
        return Approval.AFTER_QA.value  # always asked, whatever the task says

    # -- one task ---------------------------------------------------------------------------------
    async def _run_engine(self, task: Task, pid: str) -> Task:
        record = self._restored.pop(task.id, None)
        if record is None:
            await self._start_task(task)
            settings = {**self.settings, "model": self.settings["model"] or self._default_model()}
            record = SessionRecord(
                id=uuid.uuid4().hex, project_id=self.project_id, task_id=task.id, pipeline_id=pid, status="working",
                budget_usd=settings["budget_usd"], settings=settings, prompt=prompts.task_prompt(task),
                notes=await self._notes.for_session(self.project_id) if self._notes else [],
                run_id=await self._run_id(task.id) if self._run_id else None, created_at=datetime.now())
            await self._sessions.create(record)
        try:
            space = self._space(task, record)
        except SpaceError as e:
            await self._sessions.update(record.id, status="failed", error=str(e))
            await end_agents(self._sessions, record.id)
            return await self._fail_task(task, str(e))
        self._changes.at_work.add(record.id)
        settled = True  # whether every turn was counted to its end
        self._spaces[task.id] = space
        self.running = {
            "task_id": task.id, "session_id": record.id, "cost_usd": record.cost_usd, "budget_usd": record.budget_usd,
            "agents": {a.id: {"agent_id": a.id, "name": a.name, "role": a.role, "status": a.status, "action": ""}
                       for a in await self._sessions.list_agents(record.id) if a.status == "working" and a.id != LEAD_ID}}
        try:
            if record.turn == 0:
                await self._open(record, space)
            failed = await self._work(task, record, space)
            self._spaces.pop(task.id, None)
            if failed is None:
                await self._close(record, space)
        except asyncio.CancelledError:  # the backend stops: the session is found again after the restart
            self.running = None
            raise
        except SpaceError as e:
            failed, settled = str(e), False
        except Exception:
            self._spaces.pop(task.id, None)
            await self._fail(task, record, space, "failed", "系統內部錯誤", False)
            raise  # the worker fails the task
        finally:
            self._spaces.pop(task.id, None)
            self._asking.discard(task.id)
            stopped = task.id in self._stopped
            self._stopped.discard(task.id)
        if failed is None and not stopped:
            self.running = None
            done = await self._complete_task(task, [])
            await self._sessions.update(record.id, status="done")  # last: until then a restart goes on from here
            await self._tidy(record)
            return done
        failed = REASON_STOPPED if stopped else failed
        await self._fail(task, record, space, "stopped" if stopped else "failed", failed, settled)
        return await self._fail_task(task, failed)

    async def _fail(self, task: Task, record: SessionRecord, space: SessionSpace, status: str, error: str,
                    settled: bool) -> None:
        """The row first: once the space is being removed, no restart may go on with the session."""

        before = await self._sessions.get(record.id)
        await self._sessions.update(record.id, status=status, error=error)
        try:
            if not settled:
                await space.halt()
                watch = _Watch(self, task, record, space, record.turn)
                await watch.go_on(0)
                await watch.finish(False)
        except Exception as e:  # noqa: BLE001 - what it cost is not known, so the account must stay
            logger.warning("session %s: left for the next sweep, its cost can not be read: %s", record.id, e)
            settled = None
        await end_agents(self._sessions, record.id)
        if before is not None and before.status == "working":  # cut off: what is done so far, to look at
            try:
                async with asyncio.timeout(KEEP_S):
                    await self._note_proposals(record, space)
                    await self._propose(record, space)
            except Exception as e:  # noqa: BLE001 - the task has failed all the same
                logger.warning("session %s: its unfinished changes are not kept: %s", record.id, e)
        if settled is not None:
            await self._close(record, space)
        await self._tidy(record)
        self.running = None

    async def _tidy(self, record: SessionRecord) -> None:
        self._changes.at_work.discard(record.id)
        try:
            still = [r.id for r in await self._sessions.list_open(self.project_id)]
            await asyncio.to_thread(self._changes.tidy, self.project_id, still)
        except Exception:  # noqa: BLE001 - only room on the disk
            logger.exception("Could not tidy the changes of project %s", self.project_id)

    # -- what the session changes -------------------------------------------------------------------
    async def _open(self, record: SessionRecord, space: SessionSpace) -> None:
        """The copy it starts from is kept first: a second try after a restart hands over the same one."""

        def copy() -> dict[str, bytes]:
            files = self._changes.base(self.project_id, record.id)
            if files is None:
                with self._changes.locks[self.project_id]:
                    files = collect_project_files(self.project_path, [*space.exclude, STAGE + "*"])
                self._changes.save_base(self.project_id, record.id, files)
            return files

        try:
            files = await asyncio.to_thread(copy)
        except (WorkspaceError, OSError) as e:
            raise SpaceError(str(e)) from e
        await space.open(files)

    async def _propose(self, record: SessionRecord, space: SessionSpace) -> dict[str, bytes]:
        """Keep the changes so far, in place of earlier ones. Returns the whole project as the session has it."""

        base = await asyncio.to_thread(self._changes.base, self.project_id, record.id)
        if base is None:
            raise SpaceError("找不到任務開始時的專案內容")
        left = await space.result(base)

        def keep() -> dict:
            return self._changes.propose(self.project_id, record.id, *compare(base, left, space.exclude))

        try:
            await self._sessions.update(record.id, changes=await asyncio.to_thread(keep))
        except (ChangesError, OSError) as e:
            raise SpaceError(str(e)) from e
        return left.files

    async def _note_proposals(self, record: SessionRecord, space: SessionSpace) -> None:
        """What the lead would note down. It never decides how the task ends."""

        if self._notes is None:
            return
        try:
            proposals = read_proposals(await space.notes(), record.notes)
            await self._notes.propose(self.project_id, record.task_id, proposals)
        except Exception as e:  # noqa: BLE001
            logger.warning("session %s: its proposals for the notes are not kept: %s", record.id, e)

    async def _write(self, record: SessionRecord, picked: Sequence[NoteRecord] = ()) -> None:
        """The changes into the project, then the notes that go with them. Raises :class:`ChangesError` when nothing was written; then it is the
        user's turn again. The approval is kept first, so a restart goes on from here."""

        await self._sessions.update(record.id, status="writing")
        store, where = self._changes, (self.project_id, record.id, Path(self.project_path))
        try:
            await asyncio.to_thread(store.apply, *where)
            try:
                stored = await self._sessions.get(record.id)
                await self._sessions.update(record.id, changes={**(stored.changes or {}), "state": "applied"})
                if picked:
                    await self._notes.store(self.project_id, picked)
            except Exception as e:  # half an approval is none
                logger.exception("session %s: the approval could not be stored", record.id)
                await asyncio.to_thread(store.retract, *where)
                raise ChangesError("核准沒有存成功，已還原寫入的檔案，請再試一次") from e
        except ChangesError as e:
            stored, state = await self._sessions.get(record.id), await asyncio.to_thread(store.state, *where[:2])
            await self._sessions.update(
                record.id, status="awaiting_approval", changes={**(stored.changes or {}), "state": state})
            if state == "applied":  # changed again before it could be taken back
                raise ChangesError(
                    "修改已經寫入專案，但核准沒有存成功，而且檔案又被改過，無法自動還原。請再按一次核准；若要放棄，放棄後可以復原") from e
            raise

    async def deliver(self, task_id: str, picks: Sequence[Pick] = (), revision: str | None = None) -> bool:
        """Approve: write the changes, take over the picked proposals for the notes, then let the task go on.
        ``False``: it does not wait for the user. After a :class:`ChangesError` or :class:`NoteError` nothing of
        both is done and it still waits. ``revision``: the changes the user has seen."""

        if task_id in self._deciding or not self.is_awaiting_approval(task_id):
            return False
        self._deciding.add(task_id)
        try:
            record = await self._sessions.latest(self.project_id, task_id)
            if revision is not None and revision != (record.changes or {}).get("revision"):
                raise Outdated("修改內容已經更新，請重新查看差異後再核准")
            if not picks:
                await self._write(record)
            else:
                async with self._notes.locks[self.project_id]:
                    picked = await self._notes.check(self.project_id, picks)
                    await self._write(record, picked)
            return self.approve(task_id)
        finally:
            self._deciding.discard(task_id)

    def reject(self, task_id: str, note: str = "", budget_usd: float | None = None) -> bool:
        if budget_usd is not None:
            self._raised[task_id] = budget_usd
        if super().reject(task_id, note):
            return True
        self._raised.pop(task_id, None)
        return False

    def abandon(self, task_id: str) -> bool:
        """Nothing is written and the task fails; the changes can still be looked at."""

        return self._resolve_gate(task_id, "abandon", "")

    def _resolve_gate(self, task_id: str, decision: str, note: str) -> bool:
        if decision != "approve" and task_id in self._deciding:
            return False
        return super()._resolve_gate(task_id, decision, note)

    async def _close(self, record: SessionRecord, space: SessionSpace) -> None:
        try:
            await space.close()
        except Exception:  # noqa: BLE001 - the task has ended all the same
            logger.exception("Could not remove the space of session %s", record.id)

    async def stop_task(self, task_id: str) -> bool:
        """End the session of a task that is being worked on; the task then fails as stopped. From the moment
        this returns nothing new can cost money. ``False``: no such work (also while the user is asked)."""

        space = self._spaces.get(task_id)
        if space is None or task_id in self._asking:
            return False
        self._stopped.add(task_id)
        await space.halt()
        return True

    async def _work(self, task: Task, record: SessionRecord, space: SessionSpace) -> str | None:
        """Turns until the user approves (``None``) or it can not go on (the reason). A record from before a
        restart is taken up at the step it names."""

        prompt, n, asked = record.prompt, record.turn, 0
        step = record.status if n else "next"
        left = limit = record.settings["timeout_min"] * 60  # working time until the user is asked
        clock = asyncio.get_running_loop().time
        while task.id not in self._stopped:
            if step in ("next", "working"):
                if left < 1:
                    return self._too_long(record)
                began, before = clock(), None
                if step == "next":
                    n += 1
                    await self._sessions.update(record.id, status="working", turn=n, output_offset=0, prompt=prompt)
                else:
                    before = record
                problem, cut, queued = await self._turn(task, record, space, n, prompt, max(1, int(left)), before)
                left -= clock() - began - queued
                if cut:  # the container ended with the machine or Docker, not by itself
                    if record.resumes >= MAX_RESUMES:
                        return "執行環境多次中斷，不再自動接續"
                    record = replace(record, resumes=record.resumes + 1)
                    await self._sessions.update(record.id, resumes=record.resumes)
                    prompt, step = prompts.resume_prompt(), "next"
                    continue
                if problem:
                    return problem
                await self._sessions.update(record.id, status="testing")
                step = "testing"
            elif step == "testing":
                await self._note_proposals(record, space)
                check = await space.check(n, await self._propose(record, space))
                await self._report(task, check, n - asked)
                await self._sessions.update(record.id, tests_passed=check.passed)
                step = "awaiting_approval"
                if check.passed is False:
                    task.rework_count += 1
                    if self._task_repo is not None:
                        await self._task_repo.set_rework_count(self.project_id, task.id, task.rework_count)
                    if task.rework_count > task.max_reworks:
                        return REASON_TESTS
                    await self._again(task)
                    prompt, step = prompts.tests_failed_prompt(check.feedback), "next"
            elif step == "writing":  # approved before a restart
                self._asking.add(task.id)
                try:
                    await self._write(record)
                except ChangesError as e:
                    logger.warning("Task %s: approved before the restart, but not written: %s", task.id, e)
                    step = "awaiting_approval"
                    continue
                if task.status is Status.AWAITING_APPROVAL:
                    await self._gate_exit(task, LEAD_ID, "approve", "")
                return None
            else:
                self._asking.add(task.id)
                await self._sessions.update(record.id, status="awaiting_approval")
                if task.id not in self._gate_events:  # else back at its gate after a restart: announced long ago
                    await self._gate_enter(task, LEAD_ID)
                decision, note = await self._gate_wait(task)
                if decision == "approve":
                    try:
                        await self._write(record)  # done already when it came through ``deliver``
                    except ChangesError as e:
                        logger.warning("Task %s: approved, but not written: %s", task.id, e)
                        continue  # asked again
                if decision == "abandon":
                    self._set_station(LEAD_ID, "idle", None)
                    await self._set_task_status(task, Status.IN_PROGRESS)
                    return REASON_ABANDONED
                await self._gate_exit(task, LEAD_ID, decision, note)
                if decision == "approve":
                    return None
                self._asking.discard(task.id)
                left, asked = limit, n
                if budget := self._raised.pop(task.id, None):
                    await space.limit(budget)
                    await self._sessions.update(record.id, budget_usd=budget)
                    record = replace(record, budget_usd=budget)
                    self.running["budget_usd"] = budget
                await self._again(task)  # the user's wish: not counted against ``max_reworks``
                prompt, step = prompts.rework_prompt(note), "next"
        return REASON_STOPPED

    # -- after a restart of the backend -----------------------------------------------------------
    async def _found(self, task: Task) -> SessionRecord | None:
        record = await self._sessions.latest(self.project_id, task.id)
        if record is None or record.status in SESSION_OVER or record.pipeline_id != self.default_pipeline_id:
            return None
        return record

    async def costs_nothing_more(self, task: Task) -> bool:
        """Its session waits for the user or was approved, so going on after a restart spends nothing."""

        record = await self._found(task)
        return record is not None and record.status in ("awaiting_approval", "writing")

    async def restore_gate(self, task: Task) -> bool:
        record = await self._found(task)
        if record is None or record.status not in ("awaiting_approval", "writing"):
            return False
        self._take_up(task, record)
        if record.status == "awaiting_approval":
            self._gate_register(task, LEAD_ID)
        else:
            self._resuming.add(task.id)
        return True

    async def restore_interrupted(self, task: Task, since: datetime | None = None) -> tuple[str, bool] | None:
        record = await self._found(task)
        if record is None:
            return None
        self._resuming.add(task.id)
        self._take_up(task, record)
        return LEAD_ID, False

    @property
    def taken_up(self) -> set[str]:
        """The sessions from before the restart that the line will go on with."""

        return {record.id for record in self._restored.values()}

    def _take_up(self, task: Task, record: SessionRecord) -> None:
        self._restored[task.id] = record
        self._task_lines[task.id] = self.default_pipeline_id
        self._resume_first.append(task)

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
                    timeout_s: int, before: SessionRecord | None = None) -> tuple[str | None, bool, float]:
        """Run turn ``n``, or go on with it (``before``: as it was stored when the backend stopped). Returns
        the reason it failed, whether it was only cut off, and how long it waited for a place at the runner."""

        there = before is not None and await space.has(n)
        if before is not None and not there and before.output_offset > 0:
            gone = _Watch(self, task, record, space, n)  # it had begun; its container and its subagents are gone
            await gone.go_on(0)
            await gone.finish(False)
            return None, True, 0.0
        self._set_station(LEAD_ID, "working", task)
        if before is None:
            await self._emit(EVENT_STATION_UPDATE, {
                "station": LEAD_ID, "status": "working", "task": self._task_summary(task)})
        started = asyncio.get_running_loop().time()
        watch = _Watch(self, task, record, space, n)
        await watch.lead("working")
        await watch.usage()  # before anything is spent: the project may have less left than the task may cost
        queued = 0.0
        if there:
            await watch.go_on(before.output_offset)
        else:
            asked = asyncio.get_running_loop().time()
            await space.start(n, TurnSpec(
                prompt, await self._system(record, space), timeout_s, await self._roles() if self._roles else {}))
            queued = asyncio.get_running_loop().time() - asked
        ticker = asyncio.create_task(watch.tick())
        try:
            async for chunk in space.output(n, 0):
                await watch.feed(chunk)
        except asyncio.CancelledError:  # the backend stops; what is not counted yet is after the restart
            ticker.cancel()
            raise
        finally:
            watch.over.set()  # not cancelled: a record that is being written must be counted
            if not ticker.cancelled():
                await asyncio.gather(ticker, return_exceptions=True)
            await watch.keep_commands()
        end = await space.end_of(n)
        cost = await watch.finish(end.exit_code == 0 and watch.ok)
        await self._persist_deliverable(task, LEAD_ID, "\n\n".join(watch.said) or None)

        stopped = task.id in self._stopped
        if (before is not None and not watch.ok and not stopped and end.exit_code in CUT_OFF
                and not end.timed_out and not end.out_of_memory):
            return None, True, queued
        problem = None
        if stopped:
            problem = REASON_STOPPED
        elif end.exit_code != 0 or not watch.ok:
            if cost >= watch.limit or watch.ended == "error_max_budget_usd":
                shared = watch.limit < record.budget_usd
                problem = "專案或每日預算已用完" if shared else f"費用達到上限（${record.budget_usd:g}）"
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
        return problem, False, queued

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

    def __init__(self, line: SessionOrchestrator, task: Task, record: SessionRecord, space: SessionSpace, turn: int) -> None:
        self._line, self._task, self._record, self._space, self._turn = line, task, record, space, turn
        self._reader = OutputReader()
        self._doing: dict[str | None, str] = {}
        self._open: dict[str, SessionAgentRecord] = {}
        self._ran: dict[str, list[str]] = {}  # this turn, by agent
        self._ran_new = False
        self._stored = self._known_until = 0
        self._cost = -1.0
        self.limit = record.budget_usd  # less when the project or the day has less left
        self._counted = _counted(line._usage_tracker, record)
        self.over = asyncio.Event()
        self._began = datetime.now()
        self.said: list[str] = []
        self.result = self.ended = ""
        self.ok = False  # until a result says so

    async def go_on(self, offset: int) -> None:
        """The first ``offset`` bytes were handled before the restart: they are read again to know what was
        said and who is at work, but nothing is stored or announced twice."""

        self._known_until = self._stored = offset
        for row in await self._line._sessions.list_agents(self._record.id):
            if row.status == "working" and row.id != LEAD_ID:
                self._open[row.id] = row

    async def feed(self, chunk: bytes) -> None:
        old, chunk = chunk[:self._known_until], chunk[self._known_until:]
        self._known_until -= len(old)
        for event in self._reader.feed(old):
            self._note(event)
            if event.kind == "text" and event.agent is None:
                self.said.append(event.text)
            elif event.kind == "result":
                self.result, self.ok, self.ended = event.text, event.ok, event.name
        for event in self._reader.feed(chunk):
            await self._handle(event)

    def _note(self, e: SessionEvent) -> None:
        if e.command:
            self._ran.setdefault(e.agent or LEAD_ID, []).append(e.command)
            self._ran_new = True

    async def keep_commands(self) -> None:
        if not self._ran_new:
            return
        self._ran_new = False
        ran = {agent: list(commands) for agent, commands in self._ran.items()}
        try:
            await asyncio.to_thread(self._line._changes.save_commands, self._record.project_id, self._record.id, self._turn, ran)
        except (OSError, ValueError):  # only the display
            self._ran_new = True
            logger.warning("session %s: its commands are not kept", self._record.id, exc_info=True)

    async def lead(self, status: str, **changed) -> None:
        """The lead has its row from the start, so the screens can name everyone."""

        sessions = self._line._sessions
        row = next((r for r in await sessions.list_agents(self._record.id) if r.id == LEAD_ID), None) or replace(
            lead_row(self._record), started_at=self._began)
        ended = None if status == "working" else datetime.now()
        await sessions.save_agent(replace(row, status=status, ended_at=ended, **changed))

    async def _handle(self, e: SessionEvent) -> None:
        self._note(e)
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
            self.result, self.ok, self.ended = e.text, e.ok, e.name

    async def _end(self, agent: str, status: str, summary: str = "") -> None:
        await self._flush()
        row = replace(self._open.pop(agent), status=status, summary=summary, ended_at=datetime.now())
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
        if self._reader.offset > self._stored:
            self._stored = self._reader.offset
            await self._line._sessions.update(self._record.id, output_offset=self._stored)

    async def usage(self) -> Account:
        account = await self._space.account()
        await self._count(account)
        if account.cost_usd != self._cost:
            self._cost = account.cost_usd
            await self._line._sessions.update(self._record.id, cost_usd=self._cost)
            await self._line._emit_live(EVENT_SESSION_USAGE, {
                "task_id": self._task.id, "session_id": self._record.id, "cost_usd": self._cost,
                "budget_usd": self._record.budget_usd})
        return account

    async def _count(self, account: Account) -> None:
        """What is new goes into the usage records, and what the project and the day have left is the limit
        of the session (several lines spend at once)."""

        tracker = self._line._usage_tracker
        if tracker is None:
            return
        for record in await count(tracker, self._record, account, self._counted):
            await self._line._usage_recorded(self._task, record)
        left = tracker.left(self._line.project_id)
        if left is not None:
            limit = round(min(self._record.budget_usd, account.cost_usd + left), 4)
            if limit != self.limit:
                await self._space.limit(limit)
                self.limit = limit

    async def tick(self) -> None:
        n = 0
        while not self.over.is_set():
            try:
                await asyncio.wait_for(self.over.wait(), TICK_S)
                return
            except TimeoutError:
                pass
            n += 1
            try:
                await self._flush()
                if n % USAGE_EVERY == 1:  # at once: another line may have spent what was left
                    await self.usage()
                    await self.keep_commands()
            except Exception:  # noqa: BLE001 - only the display; ``finish`` settles it
                logger.warning("session %s: update failed", self._record.id, exc_info=True)

    async def finish(self, ok: bool) -> float:
        for agent in list(self._open):  # stopped along with the session
            await self._end(agent, "stopped")
        await self.lead("done" if ok else "failed", **({"summary": self.result} if self.result else {}))
        await self._flush()
        clock = asyncio.get_running_loop().time
        until = clock() + SETTLE_S
        while (account := await self.usage()).active:
            if clock() >= until:
                logger.warning("session %s: %d requests have not ended; their cost is missing", self._record.id, account.active)
                break
            await asyncio.sleep(0.5)
        await save_costs(self._line._sessions, self._record, account)
        return account.cost_usd


def lead_row(record: SessionRecord) -> SessionAgentRecord:
    return SessionAgentRecord(record.id, LEAD_ID, record.settings["lead_name"], "failed", record.created_at,
                              role=LEAD_ID, model=record.settings["model"], ended_at=record.updated_at)


async def end_agents(sessions: SessionRepository, session_id: str) -> None:
    """The session is over: nobody is at work any more, also when the runner could not be asked."""

    for row in await sessions.list_agents(session_id):
        if row.status == "working":
            await sessions.save_agent(replace(row, status="stopped", ended_at=datetime.now()))


async def save_costs(sessions: SessionRepository, record: SessionRecord, account: Account) -> None:
    """What each agent cost; the lead gets its row here if the session was lost before its first turn ended."""

    rows = await sessions.list_agents(record.id)
    if not any(row.id == LEAD_ID for row in rows):
        rows.append(lead_row(record))
    for row in rows:
        use = account.agents.get("" if row.id == LEAD_ID else row.id, Use())
        await sessions.save_agent(replace(row, input_tokens=use.input_tokens, output_tokens=use.output_tokens,
                                          cost_usd=use.cost_usd))


async def count(tracker: UsageTracker, record: SessionRecord, account: Account,
                counted: dict[str, Use] | None = None) -> list[UsageRecord]:
    """Put what the account has beyond ``counted`` (kept up to date) into the usage records."""

    counted = _counted(tracker, record) if counted is None else counted
    made = []
    for model, use in account.models.items():
        had = counted.get(model, Use())
        new = Use(use.input_tokens - had.input_tokens, use.output_tokens - had.output_tokens,
                  0.0 if account.provider == "mock" else round(use.cost_usd - had.cost_usd, 6))
        if new.input_tokens <= 0 and new.output_tokens <= 0:
            continue
        counted[model] = use
        made.append(await tracker.arecord(
            project_id=record.project_id, task_id=record.task_id, provider=account.provider, model=model,
            input_tokens=new.input_tokens, output_tokens=new.output_tokens, cost=new.cost_usd, at=_ended(record)))
    return made


def _ended(record: SessionRecord) -> datetime | None:
    return record.updated_at if record.status in SESSION_OVER else None


def _counted(tracker: UsageTracker | None, record: SessionRecord) -> dict[str, Use]:
    """What of this session is in the usage records already, by model. Read from the records themselves, so
    a restart between a record and a note about it can not count anything twice. They do not name the session,
    but the sessions of a task follow each other: what is counted after the end of one is dated at its end."""

    until = _ended(record)
    found: dict[str, Use] = {}
    for r in tracker.records() if tracker is not None else ():
        if (r.project_id, r.task_id) == (record.project_id, record.task_id) and (
                r.timestamp >= record.created_at and (until is None or r.timestamp <= until)):
            had = found.get(r.model, Use())
            found[r.model] = Use(had.input_tokens + r.input_tokens, had.output_tokens + r.output_tokens,
                                 round(had.cost_usd + r.cost, 6))
    return found
