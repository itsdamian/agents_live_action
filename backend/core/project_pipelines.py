"""The lines of one project, each with its own orchestrator (live-action-hud plan 10.2; Task 44).

"Parallel" (plan 10.2, user's ruling): every line runs one task at a time, and the lines of a project
may run at the same time. :class:`ProjectPipelines` keeps one :class:`PipelineOrchestrator` per line
(its own queue and worker) behind the interface the runtime and the REST layer already use:
``enqueue`` picks the line (the task's own, else the first matching rule, else the default),
``approve`` / ``reject`` find the line holding the gate, ``snapshot`` is the default line's with the
queue, the gates and the counters of every line.

Every line runs on its own agent instances (``BaseAgent`` is not re-entrant): whatever agents are
handed to a line go through ``agents_for(pipeline_id, agents)`` first, where the runtime swaps in
that line's own instances (Task 45). ``serial=True`` (tests, or agents shared by every line) adds a
run lock shared by the lines: one task at a time for the project.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime

from agents.base_agent import BaseAgent
from core.budget_guard import ProjectBudgetGuard
from core.pipeline import EVENT_PIPELINE_REMOVED, PipelineOrchestrator
from core.session.orchestrator import SessionOrchestrator
from core.stores import PipelineRecord
from models.lineup import Lineup, select_pipeline
from models.task import Task

logger = logging.getLogger(__name__)

# factory(pipeline_id) -> a new orchestrator for that line (built-in agents, callbacks, stores).
OrchestratorFactory = Callable[[str], PipelineOrchestrator]


class ProjectPipelines:
    def __init__(self, project_id: str, factory: OrchestratorFactory, *,
                 default_pipeline_id: str = "main", serial: bool = False) -> None:
        self.project_id = project_id
        self._factory = factory
        # session_factory(pipeline_id, settings) -> the orchestrator of a session line.
        self.session_factory: Callable[[str, dict | None], SessionOrchestrator] | None = None
        self._run_lock = asyncio.Lock() if serial else None
        # One budget for the project: every line shares the pause and only one alert goes out (Task 46).
        self.budget_guard = ProjectBudgetGuard()
        self.default_pipeline_id = default_pipeline_id
        self._routes: dict[str, dict | None] = {}
        self._checkpointer = None
        self._started = False
        self._on_lineup_applied: Callable[[Lineup], Awaitable[list[dict] | None]] | None = None
        # agents_for(pipeline_id, agents) -> the instances that line runs on (default: as given).
        self.agents_for: Callable[[str, Mapping[str, BaseAgent]], Mapping[str, BaseAgent]] = lambda pid, agents: agents
        self._orchs: dict[str, PipelineOrchestrator] = {default_pipeline_id: self._make(default_pipeline_id)}
        self.engine: str = self.default.engine  # of the lines with seats

    def _make(self, pipeline_id: str, mode: str = "seats", session: dict | None = None) -> PipelineOrchestrator:
        orch = self._factory(pipeline_id) if mode == "seats" else self.session_factory(pipeline_id, session)
        if orch.default_pipeline_id != pipeline_id:
            # A fixed line runs its own default line: built for another, it would run the wrong seats.
            raise ValueError(f"the orchestrator for line {pipeline_id!r} was built for {orch.default_pipeline_id!r}")
        orch._fixed_line = True
        orch.line_meta = self._line_meta
        orch._run_lock = self._run_lock
        orch.budget_guard = self.budget_guard
        if self._checkpointer is not None:
            orch.use_checkpointer(self._checkpointer)
        if self._on_lineup_applied is not None:
            orch.on_lineup_applied = self._on_lineup_applied
        return orch

    # -- the lines ----------------------------------------------------------------------------------

    @property
    def default(self) -> PipelineOrchestrator:
        return self._orchs[self.default_pipeline_id]

    def orchestrator(self, pipeline_id: str) -> PipelineOrchestrator:
        return self._orchs[pipeline_id]

    @property
    def orchestrators(self) -> dict[str, PipelineOrchestrator]:
        return dict(self._orchs)

    def session_line(self, pipeline_id: str) -> SessionOrchestrator | None:
        """The line's orchestrator when it is a session line."""

        orch = self._orchs.get(pipeline_id)
        return orch if orch is not None and orch.engine == "session" else None

    @property
    def _session_lines(self) -> list[SessionOrchestrator]:
        return [orch for orch in self._orchs.values() if orch.engine == "session"]

    @property
    def lineup(self) -> Lineup:
        return self.default.lineup

    @property
    def lines(self) -> tuple[Lineup, ...]:
        """Every line, the default first."""

        return tuple(orch.lineup for orch in self._orchs.values())

    def line(self, pipeline_id: str) -> Lineup:
        return self._orchs[pipeline_id].lineup

    @property
    def pending_lineup(self) -> Lineup | None:
        return self.default.pending_lineup

    def pending_lineup_of(self, pipeline_id: str) -> Lineup | None:
        return self._orchs[pipeline_id].pending_lineup

    def _line_meta(self, pipeline_id: str) -> dict | None:
        # Each line's orchestrator knows only its own line: the rules and the default are here.
        if len(self._orchs) < 2:
            return None
        return {"route": self._routes.get(pipeline_id), "is_default": pipeline_id == self.default_pipeline_id}

    def route_of(self, pipeline_id: str) -> dict | None:
        return self._routes.get(pipeline_id)

    def set_route(self, pipeline_id: str, route: dict | None) -> None:
        if pipeline_id not in self._orchs:
            raise KeyError(pipeline_id)
        self._routes[pipeline_id] = route

    def set_routes(self, routes: Mapping[str, dict | None]) -> None:
        self._routes = {pid: routes.get(pid) for pid in self._orchs}

    def line_for(self, task: Task) -> tuple[str, str | None]:
        """The line ``task`` runs on, and a warning when the line it names is gone (plan 10.1)."""

        records = [PipelineRecord(pid, pid, pid == self.default_pipeline_id, orch.lineup.ids, route=self._routes.get(pid))
                   for pid, orch in self._orchs.items()]
        return select_pipeline(records, requested=task.pipeline_id, title=task.title, priority=task.priority.value)

    @property
    def on_lineup_applied(self):
        return self._on_lineup_applied

    @on_lineup_applied.setter
    def on_lineup_applied(self, hook) -> None:
        self._on_lineup_applied = hook
        for orch in self._orchs.values():
            orch.on_lineup_applied = hook

    def adopt_lineup(self, lineup: Lineup, agents: Mapping[str, BaseAgent]) -> None:
        self._orchs[lineup.pipeline_id].adopt_lineup(lineup, self.agents_for(lineup.pipeline_id, agents))

    def adopt_lines(self, lineups: Sequence[Lineup], agents: Mapping[str, BaseAgent], *,
                    routes: Mapping[str, dict | None] | None = None,
                    sessions: Mapping[str, dict | None] | None = None) -> None:
        """Start from every line of the project (restored at startup, before the workers start).
        ``sessions``: the settings of each session line."""

        lineups = list(lineups)
        if not lineups:
            raise ValueError("a project has at least one line")
        if self.engine != "langgraph" and len(lineups) > 1:
            logger.warning("The legacy engine runs one line; ignoring lines %s of project %s",
                           [l.pipeline_id for l in lineups[1:]], self.project_id)
            lineups = lineups[:1]
        orchs: dict[str, PipelineOrchestrator] = {}
        for lineup in lineups:
            if sessions and lineup.pipeline_id in sessions:
                orchs[lineup.pipeline_id] = self._make(lineup.pipeline_id, "session", sessions[lineup.pipeline_id])
                continue
            orch = self._orchs.get(lineup.pipeline_id) or self._make(lineup.pipeline_id)
            orch.adopt_lineup(lineup, self.agents_for(lineup.pipeline_id, agents))  # may raise: nothing replaced
            orchs[lineup.pipeline_id] = orch
        self._orchs = orchs
        self.default_pipeline_id = lineups[0].pipeline_id
        self.set_routes(routes or {})

    async def request_lineup(self, lineup: Lineup, agents: Mapping[str, BaseAgent] | None = None, *,
                             roster: Sequence[dict] | None = None) -> str:
        """A line's new seats: now when that line is idle, else after its task (plan D17, per line)."""

        orch = self._orchs.get(lineup.pipeline_id)
        if orch is None:
            raise ValueError(f"no line {lineup.pipeline_id!r} in project {self.project_id}")
        if agents is not None:
            agents = self.agents_for(lineup.pipeline_id, agents)
        return await orch.request_lineup(lineup, agents, roster=roster)

    async def add_line(self, lineup: Lineup, agents: Mapping[str, BaseAgent], *, name: str,
                       route: dict | None = None, roster: Sequence[dict] | None = None,
                       mode: str = "seats", session: dict | None = None) -> None:
        """A new line with its own orchestrator, running at once (``pipeline:updated``)."""

        if self.engine != "langgraph":
            raise ValueError("the legacy engine runs one line")
        if lineup.pipeline_id in self._orchs:
            raise ValueError(f"line {lineup.pipeline_id!r} already exists")
        orch = self._make(lineup.pipeline_id, mode, session)
        if mode == "seats":
            orch.adopt_lineup(lineup, self.agents_for(lineup.pipeline_id, agents))
        self._orchs[lineup.pipeline_id] = orch
        self._routes[lineup.pipeline_id] = route
        if self._started:
            orch.start()
        await orch.announce_line(lineup.pipeline_id, name, roster)

    async def remove_line(self, pipeline_id: str) -> None:
        """Take a line away: not the default, nor one busy with a task. Its queued tasks go to the
        line they now choose (the default one, with a warning, when they named it)."""

        if pipeline_id not in self._orchs:
            raise KeyError(pipeline_id)
        if pipeline_id == self.default_pipeline_id:
            raise ValueError("the default line can not be removed")
        busy = self.busy_lines().get(pipeline_id)
        if busy is not None:
            raise ValueError(f"task {busy} runs on line {pipeline_id!r}")
        orch = self._orchs.pop(pipeline_id)
        self._routes.pop(pipeline_id, None)
        queued = self._unstarted(orch)
        await orch.stop()
        await orch._emit_live(EVENT_PIPELINE_REMOVED, {"pipeline_id": pipeline_id})
        for task in queued:
            self.enqueue(task)

    async def replace_line(self, lineup: Lineup, agents: Mapping[str, BaseAgent], *, name: str, mode: str,
                           session: dict | None = None, roster: Sequence[dict] | None = None) -> None:
        """The line goes on in the other mode, with its place, rule, counters and queued tasks. ``ValueError``
        while it is busy with a task."""

        pipeline_id = lineup.pipeline_id
        new = self._make(pipeline_id, mode, session)
        if mode == "seats":
            new.adopt_lineup(lineup, self.agents_for(pipeline_id, agents))
        busy = self.busy_lines().get(pipeline_id)
        if busy is not None:
            raise ValueError(f"task {busy} runs on line {pipeline_id!r}")
        old, self._orchs[pipeline_id] = self._orchs[pipeline_id], new
        new.done_count, new.failed_count = old.done_count, old.failed_count
        queued = self._unstarted(old)
        await old.stop()
        for task in queued:
            self.enqueue(task)
        if self._started:
            new.start()
        await new.announce_line(pipeline_id, name, roster)

    @staticmethod
    def _unstarted(orch: PipelineOrchestrator) -> list[Task]:
        """Takes the tasks that have not begun away from a line that is about to stop."""

        queued: list[Task] = []
        # A task its worker took but has not started (waiting for the run lock) goes too. Nothing
        # runs between this check and the cancel in stop(), so it can not start in between.
        if orch.taken is not None and orch.in_flight_task_id is None:
            queued.append(orch.taken)
        while not orch._queue.empty():
            queued.append(orch._queue.get_nowait()[2])
            orch._queue.task_done()
        return queued

    async def announce_line(self, pipeline_id: str, name: str, roster: Sequence[dict] | None = None) -> None:
        await self._orchs[pipeline_id].announce_line(pipeline_id, name, roster)

    # -- tasks --------------------------------------------------------------------------------------

    def enqueue(self, task: Task) -> None:
        """Queue ``task`` on its line (thread-safe like :meth:`PipelineOrchestrator.enqueue`)."""

        pipeline_id, warning = self.line_for(task)
        if warning:
            logger.warning("Task %s of project %s: %s", task.id, self.project_id, warning)
        self._orchs[pipeline_id].enqueue(task)

    @asynccontextmanager
    async def holding_queue(self):
        """No queued task starts on any line inside this block (running ones go on)."""

        async with AsyncExitStack() as stack:
            for orch in list(self._orchs.values()):
                await stack.enter_async_context(orch.holding_queue())
            yield

    def has_begun(self, task_id: str) -> bool:
        return any(orch.has_begun(task_id) for orch in self._orchs.values())

    def drop_queued(self, task_id: str) -> None:
        for orch in self._orchs.values():
            orch.drop_queued(task_id)

    @property
    def queue_size(self) -> int:
        return sum(orch.queue_size for orch in self._orchs.values())

    def use_checkpointer(self, checkpointer) -> None:
        self._checkpointer = checkpointer
        for orch in self._orchs.values():
            orch.use_checkpointer(checkpointer)

    def start(self) -> None:
        self._started = True
        for orch in self._orchs.values():
            orch.start()

    async def stop(self) -> None:
        self._started = False
        for orch in list(self._orchs.values()):
            await orch.stop()

    async def restore_gate(self, task: Task) -> bool:
        """Restart recovery: hand ``task`` to the line that has its session, else to the one its checkpoint
        names (the default when none)."""

        for line in self._session_lines:
            if await line.restore_gate(task):
                return True
        orch = await self._line_in_checkpoint(task)
        return orch is not None and await orch.restore_gate(task)

    async def _line_in_checkpoint(self, task: Task) -> PipelineOrchestrator | None:
        seats = next((orch for orch in self._orchs.values() if orch.engine == "langgraph"), None)
        if seats is None:
            return None
        orch = self._orchs.get(await seats._graph_runner.gate_pipeline_id(task) or self.default_pipeline_id)
        return orch if orch is not None and orch.engine == "langgraph" else None

    async def restore_interrupted(self, task: Task, since: datetime | None = None) -> tuple[str, bool] | None:
        """Restart recovery (phase 2b): as :meth:`restore_gate`, for a task that was being worked on."""

        for line in self._session_lines:
            if found := await line.restore_interrupted(task, since):
                return found
        orch = await self._line_in_checkpoint(task)
        return None if orch is None else await orch.restore_interrupted(task, since)

    @property
    def sessions_taken_up(self) -> set[str]:
        return set().union(*(line.taken_up for line in self._session_lines))

    @property
    def sessions_at_work(self) -> set[str]:
        """Also those that have just ended and are being removed."""

        return {line.running["session_id"] for line in self._session_lines if line.running is not None}

    async def costs_nothing_more(self, task: Task) -> bool:
        return any([await line.costs_nothing_more(task) for line in self._session_lines])

    async def stop_task(self, task_id: str) -> bool:
        """End the session that works on the task; ``False`` when none does."""

        for line in self._session_lines:
            if await line.stop_task(task_id):
                return True
        return False

    # -- gates and what is running ------------------------------------------------------------------

    def _holder(self, task_id: str) -> PipelineOrchestrator | None:
        return next((orch for orch in self._orchs.values() if orch.is_awaiting_approval(task_id)), None)

    def is_awaiting_approval(self, task_id: str) -> bool:
        return self._holder(task_id) is not None

    def session_gate(self, task_id: str) -> SessionOrchestrator | None:
        """The session line that holds the task at its gate."""

        return next((line for line in self._session_lines if line.is_awaiting_approval(task_id)), None)

    def approve(self, task_id: str) -> bool:
        orch = self._holder(task_id)
        return orch.approve(task_id) if orch is not None else False

    def reject(self, task_id: str, note: str = "") -> bool:
        orch = self._holder(task_id)
        return orch.reject(task_id, note) if orch is not None else False

    def running_task_ids(self) -> frozenset[str]:
        return frozenset().union(*(orch.running_task_ids() for orch in self._orchs.values()))

    def awaiting_task_ids(self) -> frozenset[str]:
        return frozenset().union(*(orch.awaiting_task_ids() for orch in self._orchs.values()))

    def busy_lines(self) -> dict[str, str]:
        """Line id -> the task keeping it busy (in flight, at its gate, or restored and not resumed)."""

        busy: dict[str, str] = {}
        for pid, orch in self._orchs.items():
            task_id = orch.in_flight_task_id or (orch._resume_first[0].id if orch._resume_first else None) \
                or next(iter(orch._awaiting), None)
            if task_id is not None:
                busy[pid] = task_id
        return busy

    def busy_task_id(self, pipeline_id: str | None = None) -> str | None:
        busy = self.busy_lines()
        return busy.get(pipeline_id) if pipeline_id is not None else next(iter(busy.values()), None)

    @property
    def in_flight_task_id(self) -> str | None:
        return next((o.in_flight_task_id for o in self._orchs.values() if o.in_flight_task_id), None)

    @property
    def current_pipeline_id(self) -> str | None:
        """The line of a task in flight (one of them when several run)."""

        return next((o.current_pipeline_id for o in self._orchs.values() if o.current_pipeline_id), None)

    # -- state for the snapshot ---------------------------------------------------------------------

    @property
    def _agents(self) -> dict[str, BaseAgent]:
        merged: dict[str, BaseAgent] = {}
        for orch in reversed(list(self._orchs.values())):
            merged.update(orch._agents)  # the default line's instances last, so they win
        return merged

    @property
    def station_states(self) -> dict[str, dict]:
        return self.default.station_states

    def line_stations(self, pipeline_id: str) -> dict[str, dict]:
        orch = self._orchs.get(pipeline_id)
        return {} if orch is None else orch.line_stations(pipeline_id)

    def is_working(self) -> bool:
        return any(orch.is_working() for orch in self._orchs.values())

    def is_budget_paused(self) -> bool:
        return any(orch.is_budget_paused() for orch in self._orchs.values())

    # The runtime sets the counters from the database (DB mode); file mode tallies per line.
    @property
    def done_count(self) -> int:
        return sum(orch.done_count for orch in self._orchs.values())

    @done_count.setter
    def done_count(self, value: int) -> None:
        for orch in self._orchs.values():
            orch.done_count = 0
        self.default.done_count = value

    @property
    def failed_count(self) -> int:
        return sum(orch.failed_count for orch in self._orchs.values())

    @failed_count.setter
    def failed_count(self, value: int) -> None:
        for orch in self._orchs.values():
            orch.failed_count = 0
        self.default.failed_count = value

    def snapshot(self) -> dict:
        """The default line's snapshot with the queue, gates, counters and pause of every line."""

        snap = self.default.snapshot()
        snap["queue_size"] = self.queue_size
        snap["done_count"] = self.done_count
        snap["failed_count"] = self.failed_count
        snap["budget_paused"] = self.is_budget_paused()
        snap["awaiting_approval"] = [dict(gate) for orch in self._orchs.values() for gate in orch._awaiting.values()]
        return snap

    def __getattr__(self, name: str):
        # Anything else (tests reach for the graph runner, the worker...) is the default line's.
        orchs = self.__dict__.get("_orchs")
        if name.startswith("__") or not orchs:
            raise AttributeError(name)
        return getattr(orchs[self.__dict__["default_pipeline_id"]], name)
