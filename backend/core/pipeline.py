"""Pipeline orchestrator.

Runs the PM -> SWE -> QA assembly line for one project. Pending tasks are
enqueued (typically by the :class:`~core.task_watcher.TaskWatcher` callback)
into a priority queue and processed by an async worker loop:

* **Priority scheduling** — tasks are ordered critical > high > medium > low;
  ties are FIFO by enqueue order (Requirement 6.6).
* **Station flow** — each task passes PM -> SWE -> QA, every station receiving
  the previous station's output as context (Requirements 6.1, 6.2).
* **Rework loop** — when QA fails, the task and QA's failure report are re-sent
  to SWE; after ``task.max_reworks`` failed attempts the task is marked failed
  (Requirements 6.3, 6.4).
* **Fault isolation** — a failing agent (``AgentResult.success == False``)
  fails that task only; the worker loop keeps serving the queue
  (Requirement 6.5).
* **Events** — every state change is reported through an ``on_event`` callback
  so the WebSocket layer can broadcast it to the frontend (Requirement 7.1),
  and every status change is written back to ``tasks.yaml``
  (Requirement 5.5).

Agent ``run`` calls are synchronous (they block on LLM I/O), so they are
executed with :func:`asyncio.to_thread` to keep the event loop responsive.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import config
from agents.base_agent import AgentResult, BaseAgent
from agents.devops_agent import EVENT_DEVOPS_ALERT, AlertLevel
from agents.qa_agent import QAAgent
from core.budget_guard import ProjectBudgetGuard
from core.deliverables import last_sequence, write_deliverable, write_deliverable_at
from core.stores import LineupRepository, PipelineRecord, TaskRepository
from core.task_watcher import write_task_status
from core.usage_tracker import UsageRecord, UsageTracker
from models.lineup import (
    BUILTIN_SEATS, DEFAULT_LINEUP, DEFAULT_PIPELINE_NAME, AgentView, InvalidLineup, Lineup, Seat,
    execution_mode_for, lineup_errors, select_pipeline,
)
from models.task import Approval, Priority, Status, Task

logger = logging.getLogger(__name__)

# Ordinal used by the priority queue: lower value = served first.
PRIORITY_ORDER: dict[Priority, int] = {
    Priority.CRITICAL: 0,
    Priority.HIGH: 1,
    Priority.MEDIUM: 2,
    Priority.LOW: 3,
}

# Event names pushed through ``on_event`` (see design "WebSocket 事件格式").
EVENT_TASK_CREATED = "task:created"
EVENT_STATION_UPDATE = "station:update"
EVENT_TASK_COMPLETED = "task:completed"
EVENT_TASK_FAILED = "task:failed"
# Emitted after each LLM call is costed so the UI can show accumulated spend.
EVENT_USAGE_UPDATE = "usage:update"
# Human-in-the-loop approval gate events (task 17): the pipeline pauses and
# emits ``task:awaiting_approval``; the approve/reject decision then produces a
# ``task:approved`` / ``task:rejected`` event as the pipeline resumes.
EVENT_TASK_AWAITING_APPROVAL = "task:awaiting_approval"
EVENT_TASK_APPROVED = "task:approved"
EVENT_TASK_REJECTED = "task:rejected"
# Live channel (plan D16, section 6.3): sent through ``on_live_event`` only, never ``on_event``.
EVENT_AGENT_PHASE = "agent:phase"
EVENT_AGENT_TOKEN = "agent:token"
EVENT_RUN_EXECUTED = "run:executed"
EVENT_AGENT_JOINED = "agent:joined"
EVENT_AGENT_LEFT = "agent:left"
EVENT_PIPELINE_UPDATED = "pipeline:updated"
EVENT_PIPELINE_PENDING = "pipeline:pending"
EVENT_PIPELINE_REMOVED = "pipeline:removed"

# Station keys used in events and snapshots.
STATION_PM = "pm"
STATION_SWE = "swe"
STATION_QA = "qa"
STATIONS = (STATION_PM, STATION_SWE, STATION_QA)

# Callback invoked as ``on_event(event_name, data)``; may be sync or async.
EventCallback = Callable[[str, dict], object]


class PipelineOrchestrator:
    """Priority-ordered PM -> SWE -> QA pipeline for a single project.

    Args:
        project_id: The project's id (folder name); included in events.
        project_path: Project root directory. Used for agent log files and for
            writing task status back to ``tasks.yaml``.
        pm_agent / swe_agent / qa_agent: The three station agents.
        on_event: Optional callback receiving ``(event_name, data)`` for every
            pipeline state change. Awaited when it returns an awaitable.
        write_status: Whether to write status changes back to ``tasks.yaml``
            (Requirement 5.5). Tests without a tasks file may disable it.
        write_deliverables: Whether to persist each successful station's output
            as deliverable files under ``deliverables/{task_id}/``. Tests that
            only care about scheduling may disable it.
        engine: ``"legacy"`` (the original loop) or ``"langgraph"``. ``None``
            reads the ``PIPELINE_ENGINE`` environment variable (default
            ``langgraph``). An unknown name raises :class:`ValueError`.
        task_repo: Where task status changes are stored. ``None`` (file mode, the
            default) keeps writing them back to ``tasks.yaml`` through
            ``write_task_status``. With a repository (``TASK_STORE=db``) the status goes
            to the repository and ``tasks.yaml`` is never written (plan D3).
        lineup: The seats of the line (plan D17). ``None`` is the default lineup (pm, swe, qa).
            The legacy engine only runs the default lineup: anything else is replaced by it
            with a warning.
        extra_agents: The agents of the custom seats, by seat id.
        lineup_repo: Where the pipeline's seats are kept (DB mode). With it, a lineup change
            that has to wait for the running task is recorded in ``pipelines.pending_seats``
            and the applied seats are written to ``pipelines.seats``.
        on_live_event: Optional callback for the live channel (plan D16): ``agent:phase`` and the
            lineup events. Nothing sent here goes to ``on_event``, and without it ``on_event``
            receives exactly the same events (AC13).
    """

    def __init__(
        self,
        project_id: str,
        project_path: str | Path,
        pm_agent: BaseAgent,
        swe_agent: BaseAgent,
        qa_agent: BaseAgent,
        on_event: EventCallback | None = None,
        write_status: bool = True,
        write_deliverables: bool = True,
        usage_tracker: UsageTracker | None = None,
        engine: str | None = None,
        task_repo: TaskRepository | None = None,
        lineup: Lineup | None = None,
        extra_agents: Mapping[str, BaseAgent] | None = None,
        lineup_repo: LineupRepository | None = None,
        on_live_event: EventCallback | None = None,
        fixed_line: bool = False,
        run_lock: asyncio.Lock | None = None,
        budget_guard: ProjectBudgetGuard | None = None,
        stream_tokens: bool = False,
    ) -> None:
        self.project_id = project_id
        # Stream the agents' tokens to the live channel as ``agent:token`` (plan D16, Task 31): the
        # runtime turns it on; with it off (the default) the live channel carries only
        # ``agent:phase`` and every agent calls its LLM without streaming, as before.
        self.stream_tokens = stream_tokens
        # One line of a ProjectPipelines (plan 10.2): every task given to it runs on its line (the
        # facade chose it), and a task naming another line is no warning here.
        self._fixed_line = fixed_line
        # pipeline_id -> the extra keys ``pipeline:updated`` carries for that line (``route``,
        # ``is_default``), or None to send none. A ProjectPipelines sets it on each of its lines (it
        # holds the rules and the default); left unset, the orchestrator answers from its own lines.
        self.line_meta: Callable[[str], dict | None] | None = None
        # Held while a task runs, when the lines of a project still share their agent instances
        # (one task at a time for the project, Task 44; each line gets its own agents in Task 45).
        self._run_lock = run_lock
        self.project_path = Path(project_path)
        self._agents = {
            STATION_PM: pm_agent,
            STATION_SWE: swe_agent,
            STATION_QA: qa_agent,
        }
        self._on_event = on_event
        self._on_live_event = on_live_event
        self._write_status = write_status
        self._task_repo = task_repo
        self._write_deliverables = write_deliverables
        self._usage_tracker = usage_tracker
        # Set once a budget ceiling is crossed; blocks further enqueueing until
        # cleared. A dedicated critical devops:alert is emitted only on the
        # transition into the paused state (task 16). The guard is the project's, shared by its
        # lines (Task 46): one pause, one alert for the whole project.
        self.budget_guard = budget_guard if budget_guard is not None else ProjectBudgetGuard()

        self.engine = (
            config.get_pipeline_engine()
            if engine is None
            else config.normalize_pipeline_engine(engine)
        )
        if self.engine == "langgraph":
            # Imported lazily so the legacy engine never loads langgraph.
            from core.pipeline_graph import PipelineGraphRunner

            self._graph_runner = PipelineGraphRunner(self)

        self._queue: asyncio.PriorityQueue[tuple[int, int, Task]] = (
            asyncio.PriorityQueue()
        )
        # FIFO tiebreaker for tasks sharing a priority (Requirement 6.6).
        self._seq = itertools.count()
        # Restart recovery (plan D7): tasks whose gate was restored from the checkpointer. The
        # worker resumes them before taking anything from the queue, so the line still runs one
        # task at a time, exactly as when the worker waited at the gate before the restart.
        self._resume_first: list[Task] = []
        # Of those, the tasks stopped in the middle of a station (phase 2b): the graph runner goes on
        # from their checkpoint instead of starting them over.
        self._resuming: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker: asyncio.Task | None = None
        # The task the worker took from the queue and has not finished (it may still wait for the
        # run lock, not started yet): removing the line hands it to another one (Task 44).
        self.taken: Task | None = None
        # Held while the worker decides whether a queued task still runs, and while one is cancelled.
        self._take_lock = asyncio.Lock()

        # Human-in-the-loop approval gates (task 17). When a task pauses at a
        # gate an :class:`asyncio.Event` is registered here keyed by task id;
        # the approve/reject endpoints resolve it by recording a decision and
        # setting the event. ``_awaiting`` mirrors the currently-paused tasks so
        # a freshly-connected client's snapshot can render the gate.
        self._approval_gates: dict[str, asyncio.Event] = {}
        self._approval_decisions: dict[str, tuple[str, str]] = {}
        self._awaiting: dict[str, dict] = {}
        # ``_resolve_gate`` pops the gate from ``_approval_gates`` the moment a
        # decision arrives, so the waiter keeps its own reference to the Event
        # here (set by ``_gate_enter``, cleared by ``_gate_wait``).
        self._gate_events: dict[str, asyncio.Event] = {}
        # Ids of the tasks inside process_task right now (the note wall's live status, plan §7).
        self._running: set[str] = set()

        self.done_count = 0
        self.failed_count = 0

        # Lines (plan D17, 10.1). A project has 1-3 lines, one of them the default; each task runs on
        # the line chosen for it when it starts (``line_for``), one task at a time for the whole
        # project (phase 4). The running task keeps the graph it started with; a change asked for
        # while a task is in flight waits in _pending_lineups until that task ends.
        self._lineup_repo = lineup_repo
        self.default_pipeline_id: str = (lineup or DEFAULT_LINEUP).pipeline_id
        self._lines: dict[str, Lineup] = {}
        self._routes: dict[str, dict | None] = {}
        # Snapshot state pushed to newly-connected WebSocket clients: each line's seats.
        self._stations: dict[str, dict[str, dict]] = {
            self.default_pipeline_id: {
                station: {"status": "idle", "task_id": None, "task_title": None} for station in STATIONS
            }
        }
        # The line of the task in flight (the envelope's pipeline_id, plan 10.1), the line of the
        # last task (for a failure reported after process_task returned), and each task's line
        # while it runs or waits restored at its gate.
        self.current_pipeline_id: str | None = None
        self._last_pipeline_id: str | None = None
        self._task_lines: dict[str, str] = {}
        self.extra_agents: dict[str, BaseAgent] = {}
        self.in_flight_task_id: str | None = None
        self._pending_lineups: dict[str, tuple[Lineup, dict[str, BaseAgent], list[dict] | None]] = {}
        # Called with the applied lineup before its events go out (the runtime deletes the
        # agents that were leaving with the running task); may return the roster to announce.
        self.on_lineup_applied: Callable[[Lineup], Awaitable[list[dict] | None]] | None = None
        self._set_lineup(self._accepted(lineup or DEFAULT_LINEUP), dict(extra_agents or {}))

    # -- lines (plan D17, 10.1) ---------------------------------------------------

    @property
    def lineup(self) -> Lineup:
        """The default line's seats (the only line of most projects)."""

        return self._lines[self.default_pipeline_id]

    @property
    def lines(self) -> tuple[Lineup, ...]:
        """Every line, the default first."""

        return tuple(self._lines.values())

    def line(self, pipeline_id: str) -> Lineup:
        return self._lines[pipeline_id]

    @property
    def station_states(self) -> dict[str, dict]:
        """The default line's stations (``snapshot()["stations"]``)."""

        return self._stations[self.default_pipeline_id]

    @station_states.setter
    def station_states(self, states: dict[str, dict]) -> None:
        self._stations[self.default_pipeline_id] = states

    def line_stations(self, pipeline_id: str) -> dict[str, dict]:
        """A copy of one line's stations (snapshot ``pipelines[].stations``)."""

        return {k: dict(v) for k, v in self._stations.get(pipeline_id, {}).items()}

    def is_working(self) -> bool:
        return any(s["status"] == "working" for line in self._stations.values() for s in line.values())

    def set_routes(self, routes: Mapping[str, dict | None]) -> None:
        """The rule of each line (plan 10.1); a line not named has none."""

        self._routes = {pid: routes.get(pid) for pid in self._lines}

    def line_for(self, task: Task) -> tuple[str, str | None]:
        """The line ``task`` runs on, and a warning when the line it names is gone (plan 10.1)."""

        if self._fixed_line:
            return self.default_pipeline_id, None
        records = [
            PipelineRecord(pid, pid, pid == self.default_pipeline_id, lineup.ids, route=self._routes.get(pid))
            for pid, lineup in self._lines.items()
        ]
        return select_pipeline(records, requested=task.pipeline_id, title=task.title,
                               priority=task.priority.value)

    def event_pipeline_id(self, event: str, data: dict) -> str | None:
        """The line an event belongs to, for the envelope; ``None`` while the project has one line.

        A project with one line sends its events exactly as before (no ``pipeline_id``).
        """

        if event == EVENT_PIPELINE_REMOVED:
            return data.get("pipeline_id")
        if len(self._lines) < 2:
            return None
        if event in (EVENT_AGENT_LEFT, EVENT_AGENT_JOINED, EVENT_PIPELINE_PENDING, EVENT_PIPELINE_REMOVED):
            return data.get("pipeline_id")
        if event == EVENT_PIPELINE_UPDATED:
            return (data.get("pipeline") or {}).get("id")
        return self.current_pipeline_id or self._last_pipeline_id

    def _accepted(self, lineup: Lineup) -> Lineup:
        """``lineup``, or the default one when this engine can not run it."""

        if self.engine != "langgraph" and not lineup.is_default():
            logger.warning(
                "The legacy engine only runs the default lineup; ignoring seats %s of project %s",
                list(lineup.ids), self.project_id,
            )
            return DEFAULT_LINEUP
        return lineup

    def _set_lineup(self, lineup: Lineup, agents: dict[str, BaseAgent]) -> None:
        missing = [s.id for s in lineup.seats if not s.builtin and s.id not in agents]
        if missing:
            raise ValueError(f"no agent for the custom seat(s) {missing}")
        pid = lineup.pipeline_id
        if self.engine == "langgraph":
            # Compile first: a lineup whose graph can not be built leaves everything as it was.
            # The runner's own lineup is the default line's; another line's graph is only cached.
            if pid == self.default_pipeline_id:
                self._graph_runner.use_lineup(lineup)
            else:
                self._graph_runner.compiled(lineup)
        # Built-in agents may be replaced too (a rebuilt agent after an LLM change, plan D21).
        for station in STATIONS:
            if station in agents:
                self._agents[station] = agents[station]
        for key in [k for k in self._agents if k not in STATIONS]:
            del self._agents[key]
        self.extra_agents = {k: v for k, v in agents.items() if k not in STATIONS}
        self._agents.update(self.extra_agents)
        self._lines[pid] = lineup
        if pid == self.default_pipeline_id:
            # Each task sets the modes of its own line again when it starts (plan 10.2a E-a).
            self._set_execution_modes(lineup)
        idle = {"status": "idle", "task_id": None, "task_title": None}
        before = self._stations.get(pid, {})
        self._stations[pid] = {seat.id: before.get(seat.id, dict(idle)) for seat in lineup.seats}

    def _set_execution_modes(self, lineup: Lineup) -> None:
        """Tell each agent which prompt note fits this lineup (execution-station plan E6).

        Done when the lineup is applied (not when agents are built), so a task already running on
        the previous lineup keeps the notes it started with. Without a run seat every mode is
        ``None``: the text-only note, exactly as before the execution station.
        """

        templates: dict[str, str] = {}
        for seat in lineup.seats:
            if seat.kind == "run" and (run_agent := self._agents.get(seat.id)) is not None:
                settings = getattr(run_agent, "settings", None)
                templates[seat.id] = getattr(settings, "template", None) or "custom"
        for seat in lineup.seats:
            agent = self._agents.get(seat.id)
            if agent is not None and hasattr(agent, "llm_client"):
                agent.execution_mode = execution_mode_for(lineup, seat.id, templates)

    def adopt_lineup(self, lineup: Lineup, agents: Mapping[str, BaseAgent]) -> None:
        """Start from ``lineup`` (restored at startup): no events, nothing written to the repository.

        ``agents`` are the project's agent instances by id (built-ins included, which replace the
        ones given to the constructor). Raises like :meth:`request_lineup` for a lineup that can
        not run; then nothing changes.
        """

        errors = lineup_errors(lineup)
        if errors:
            raise InvalidLineup(errors)
        self._set_lineup(self._accepted(lineup), dict(agents))

    def adopt_lines(
        self,
        lineups: Sequence[Lineup],
        agents: Mapping[str, BaseAgent],
        *,
        routes: Mapping[str, dict | None] | None = None,
    ) -> None:
        """Start from every line of the project (restored at startup), the default one first.

        Like :meth:`adopt_lineup`: no events, nothing written. Raises ``InvalidLineup`` /
        ``ValueError`` for a line that can not run; then nothing changes. The legacy engine runs
        the default line only.
        """

        lineups = list(lineups)
        if not lineups:
            raise ValueError("a project has at least one line")
        for lineup in lineups:
            errors = lineup_errors(lineup)
            if errors:
                raise InvalidLineup(errors)
        if self.engine != "langgraph" and len(lineups) > 1:
            logger.warning("The legacy engine runs one line; ignoring lines %s of project %s",
                           [l.pipeline_id for l in lineups[1:]], self.project_id)
            lineups = lineups[:1]
        saved = (self.default_pipeline_id, dict(self._lines), dict(self._stations), dict(self._agents),
                 dict(self.extra_agents))
        self.default_pipeline_id = lineups[0].pipeline_id
        self._lines = {}
        try:
            for lineup in lineups:
                self._set_lineup(self._accepted(lineup), dict(agents))
        except Exception:
            self.default_pipeline_id, self._lines, self._stations, self._agents, self.extra_agents = saved
            if self.engine == "langgraph":
                self._graph_runner.use_lineup(self.lineup)
            raise
        self._stations = {pid: states for pid, states in self._stations.items() if pid in self._lines}
        self.set_routes(routes or {})

    def route_of(self, pipeline_id: str) -> dict | None:
        return self._routes.get(pipeline_id)

    def set_route(self, pipeline_id: str, route: dict | None) -> None:
        if pipeline_id not in self._lines:
            raise KeyError(pipeline_id)
        self._routes[pipeline_id] = route

    def _own_line_meta(self, pipeline_id: str) -> dict | None:
        if len(self._lines) < 2:
            return None
        return {"route": self._routes.get(pipeline_id), "is_default": pipeline_id == self.default_pipeline_id}

    def _pipeline_payload(self, pipeline_id: str, name: str, seats: Sequence[str]) -> dict:
        """The ``pipeline`` of ``pipeline:updated``. With several lines it also carries the line's
        ``route`` and ``is_default`` (Task 43b); a project with one line sends it exactly as before."""

        payload = {"id": pipeline_id, "name": name, "seats": list(seats)}
        meta = self.line_meta(pipeline_id) if self.line_meta is not None else self._own_line_meta(pipeline_id)
        if meta:
            payload.update(meta)
        return payload

    async def announce_line(self, pipeline_id: str, name: str, roster: Sequence[dict] | None = None) -> None:
        """``pipeline:updated`` for a line whose name or rule changed (its seats did not)."""

        await self._emit_live(EVENT_PIPELINE_UPDATED, {
            "pipeline": self._pipeline_payload(pipeline_id, name, self._lines[pipeline_id].ids),
            "agents": [dict(view) for view in (roster if roster is not None else self._fallback_roster())],
        })

    def busy_lines(self) -> dict[str, str]:
        """Line id -> the task that keeps it busy (in flight, or waiting at its gate, also one restored
        after a restart and not resumed yet)."""

        return {pid: task_id for task_id, pid in self._task_lines.items()}

    async def add_line(
        self,
        lineup: Lineup,
        agents: Mapping[str, BaseAgent],
        *,
        name: str,
        route: dict | None = None,
        roster: Sequence[dict] | None = None,
    ) -> None:
        """A new (never default) line, usable at once: a task in flight is not affected (plan 10.1).

        Only agents not known yet are taken from ``agents``; the running instances stay. Raises
        ``InvalidLineup`` / ``ValueError`` (an existing id, the legacy engine, a missing agent); then
        nothing changes. Live event: ``pipeline:updated`` for the new line.
        """

        if self.engine != "langgraph":
            raise ValueError("the legacy engine runs one line")
        if lineup.pipeline_id in self._lines:
            raise ValueError(f"line {lineup.pipeline_id!r} already exists")
        errors = lineup_errors(lineup)
        if errors:
            raise InvalidLineup(errors)
        known = {**{k: v for k, v in self._agents.items() if k not in STATIONS},
                 **{k: v for k, v in agents.items() if k not in self._agents}}
        self._set_lineup(lineup, known)
        self._routes[lineup.pipeline_id] = route
        await self._emit_live(EVENT_PIPELINE_UPDATED, {
            "pipeline": self._pipeline_payload(lineup.pipeline_id, name, lineup.ids),
            "agents": [dict(view) for view in (roster if roster is not None else self._fallback_roster())],
        })

    async def remove_line(self, pipeline_id: str) -> None:
        """Take a line away (plan 10.1). Not the default one, nor one a task is busy on
        (``ValueError``). Its pending tasks go to the default line when they start (with a warning).
        Live event: ``pipeline:removed``.
        """

        if pipeline_id not in self._lines:
            raise KeyError(pipeline_id)
        if pipeline_id == self.default_pipeline_id:
            raise ValueError("the default line can not be removed")
        if pipeline_id in self.busy_lines():
            raise ValueError(f"task {self.busy_lines()[pipeline_id]} runs on line {pipeline_id!r}")
        del self._lines[pipeline_id]
        self._stations.pop(pipeline_id, None)
        self._routes.pop(pipeline_id, None)
        self._pending_lineups.pop(pipeline_id, None)
        await self._emit_live(EVENT_PIPELINE_REMOVED, {"pipeline_id": pipeline_id})

    @property
    def pending_lineup(self) -> Lineup | None:
        """The default line's seats waiting for the running task to end."""

        return self.pending_lineup_of(self.default_pipeline_id)

    def pending_lineup_of(self, pipeline_id: str) -> Lineup | None:
        pending = self._pending_lineups.get(pipeline_id)
        return None if pending is None else pending[0]

    async def request_lineup(
        self,
        lineup: Lineup,
        agents: Mapping[str, BaseAgent] | None = None,
        *,
        roster: Sequence[dict] | None = None,
    ) -> str:
        """Change the line's seats: ``"now"`` when idle, else ``"next_task"`` (plan D17, AC18).

        ``agents`` are the agents of the custom seats (and any rebuilt built-in agent); ``None``
        keeps the current ones. A change asked for while a task is in flight is applied as soon
        as that task ends (after ``task:completed`` / ``task:failed``; again at the next task's
        start if still pending); the running task finishes on the lineup it started with. Runs on
        the orchestrator's event loop.

        ``roster`` is the project's whole roster as AgentView dicts (the runtime knows each
        agent's LLM settings); it is what ``pipeline:updated`` carries. Without it a roster is
        made from the seats and the agents' clients.

        Live events: applied -> ``agent:left`` / ``agent:joined`` for every seat that left or
        joined, then ``pipeline:updated``; deferred -> ``pipeline:pending``.

        Raises ``InvalidLineup`` (a ``ValueError``) for a lineup that can not run, and
        ``ValueError`` when a custom seat has no agent; either way nothing changes.
        """

        errors = lineup_errors(lineup)
        if errors:
            # Refused before anything changes: no new lineup, no pending one, no events.
            raise InvalidLineup(errors)
        lineup = self._accepted(lineup)
        if lineup.pipeline_id not in self._lines:
            raise ValueError(f"no line {lineup.pipeline_id!r} in project {self.project_id}")
        agents = dict(self.extra_agents if agents is None else agents)
        missing = [s.id for s in lineup.seats if not s.builtin and s.id not in agents]
        if missing:
            raise ValueError(f"no agent for the custom seat(s) {missing}")
        roster = None if roster is None else [dict(view) for view in roster]
        # A task restored at its gate after a restart and not resumed yet counts as in flight:
        # its checkpoint belongs to the graph of the current lineup (plan D17, 2026-11-23).
        busy_with = self.in_flight_task_id or (self._resume_first[0].id if self._resume_first else None)
        if busy_with is None:
            await self._apply_lineup(lineup, agents, roster)
            return "now"
        # Newest last: a replaced change moves to the back, so the agents it carries win (below).
        self._pending_lineups.pop(lineup.pipeline_id, None)
        self._pending_lineups[lineup.pipeline_id] = (lineup, agents, roster)
        if self._lineup_repo is not None:
            await self._lineup_repo.set_pending_seats(self.project_id, lineup.pipeline_id, lineup.ids)
        await self._emit_live(
            EVENT_PIPELINE_PENDING,
            {
                "pipeline_id": lineup.pipeline_id,
                "seats": list(lineup.ids),
                "reason": "task_in_flight",
                "task_id": busy_with,
            },
        )
        logger.info("Lineup change of project %s waits for task %s: %s",
                    self.project_id, busy_with, list(lineup.ids))
        return "next_task"

    async def _apply_lineup(
        self, lineup: Lineup, agents: dict[str, BaseAgent], roster: list[dict] | None = None
    ) -> None:
        before = self._lines.get(lineup.pipeline_id, lineup)
        self._set_lineup(lineup, agents)
        self._pending_lineups.pop(lineup.pipeline_id, None)
        name = DEFAULT_PIPELINE_NAME
        if self._lineup_repo is not None:
            stored = await self._lineup_repo.get_pipeline(self.project_id, lineup.pipeline_id)
            if stored is None:
                stored = PipelineRecord(lineup.pipeline_id, DEFAULT_PIPELINE_NAME,
                                        lineup.pipeline_id == self.default_pipeline_id, lineup.ids)
            name = stored.name
            await self._lineup_repo.save_pipeline(
                self.project_id, replace(stored, seats=lineup.ids, pending_seats=None)
            )
        logger.info("Project %s now runs the lineup %s", self.project_id, list(lineup.ids))
        if self.on_lineup_applied is not None:
            try:
                fresh = await self.on_lineup_applied(lineup)
            except Exception:  # the lineup is applied either way; the next apply retries
                logger.exception("on_lineup_applied failed for project %s", self.project_id)
            else:
                if fresh is not None:
                    roster = [dict(view) for view in fresh]
        await self._emit_lineup_events(before, lineup, name, roster)

    def _fallback_roster(self) -> list[dict]:
        """AgentViews made from what the orchestrator knows (used when no roster is given)."""

        seats = {seat.id: seat for seat in BUILTIN_SEATS}
        for agent_id, agent in self.extra_agents.items():
            seat = getattr(agent, "seat", None)
            if isinstance(seat, Seat):
                seats[agent_id] = seat
        for lineup in self._lines.values():
            for seat in lineup.seats:
                seats.setdefault(seat.id, seat)
        views = []
        for seat in seats.values():
            client = getattr(self._agents.get(seat.id), "llm_client", None)
            mock = bool(getattr(client, "is_mock", True))
            effective = {
                "provider": "mock" if mock else getattr(client, "provider", "unknown"),
                "model": getattr(client, "model", "mock-model"),
                "source": "project",
                "mock_reason": "configured_mock" if mock else None,
            }
            views.append(AgentView.from_seat(seat, llm=None, effective_llm=effective).to_dict())
        return views

    async def _emit_lineup_events(
        self, before: Lineup, after: Lineup, name: str, roster: list[dict] | None
    ) -> None:
        if self._on_live_event is None:
            return
        views = roster if roster is not None else self._fallback_roster()
        by_id = {view["id"]: view for view in views}
        for seat in before.seats:
            if seat.id not in after.ids:
                await self._emit_live(
                    EVENT_AGENT_LEFT, {"agent_id": seat.id, "pipeline_id": after.pipeline_id}
                )
        for position, seat in enumerate(after.seats):
            if seat.id not in before.ids:
                view = by_id.get(seat.id) or AgentView.from_seat(
                    seat, llm=None, effective_llm={"provider": "mock", "model": "mock-model",
                                                   "source": "project", "mock_reason": "configured_mock"}
                ).to_dict()
                await self._emit_live(
                    EVENT_AGENT_JOINED,
                    {"agent": dict(view), "pipeline_id": after.pipeline_id, "position": position},
                )
        await self._emit_live(
            EVENT_PIPELINE_UPDATED,
            {
                "pipeline": self._pipeline_payload(after.pipeline_id, name, after.ids),
                "agents": [dict(view) for view in views],
            },
        )

    async def _apply_pending_lineup(self) -> None:
        # Every line shares one set of agent instances, and applying a line replaces them with the
        # agents its request carried. With several lines waiting, each request may have been made
        # with a different roster (an agent added in between): apply every line with all of them
        # together, a newer request's instance winning, so no line loses an agent it seats.
        pending = list(self._pending_lineups.values())
        merged: dict[str, BaseAgent] = {}
        for _, agents, _ in pending:
            merged.update(agents)
        for lineup, _, roster in pending:
            await self._apply_lineup(lineup, dict(merged), roster)

    # -- enqueueing -----------------------------------------------------------

    def enqueue(self, task: Task) -> None:
        """Queue a task for processing, ordered by priority then FIFO.

        Thread-safe: the TaskWatcher fires its callback from a watchdog thread,
        so when the orchestrator's loop is running the put is marshalled onto
        it with ``call_soon_threadsafe``.

        When a budget ceiling has been crossed the task is dropped rather than
        enqueued, so no further LLM spend is incurred until the budget is reset
        (task 16).
        """

        if self.is_budget_paused():
            logger.warning(
                "Budget exceeded for project %s — enqueue paused; skipping task %s (%s)",
                self.project_id,
                task.id,
                task.title,
            )
            return

        item = (PRIORITY_ORDER[task.priority], next(self._seq), task)
        loop = self._loop
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        # From another thread (the watcher, a sync endpoint) the put has to go through the loop; on
        # the loop itself it happens now, so the task is in the queue before anything else runs
        # (a line removed right after still finds it and hands it on: QA gate H, F1).
        if loop is not None and loop.is_running() and current is not loop:
            loop.call_soon_threadsafe(self._queue.put_nowait, item)
        else:
            self._queue.put_nowait(item)
        logger.info(
            "Enqueued task %s (%s, priority=%s) for project %s",
            task.id,
            task.title,
            task.priority.value,
            self.project_id,
        )

    @asynccontextmanager
    async def holding_queue(self):
        """No queued task starts inside this block (the running one goes on)."""

        async with self._take_lock:
            yield

    def has_begun(self, task_id: str) -> bool:
        """Whether the worker has taken ``task_id``: running, or about to."""

        return task_id in self._running or (self.taken is not None and self.taken.id == task_id)

    def drop_queued(self, task_id: str) -> None:
        """Forget ``task_id`` in the queue: a later task with the same id is another task."""

        items = [self._queue.get_nowait() for _ in range(self._queue.qsize())]
        for item in items:
            if item[2].id != task_id:
                self._queue.put_nowait(item)
        for _ in items:
            self._queue.task_done()

    @property
    def queue_size(self) -> int:
        """Number of tasks waiting in the queue."""

        return self._queue.qsize()

    def use_checkpointer(self, checkpointer) -> None:
        """Graph engine: checkpoint into ``checkpointer`` from now on (plan D7).

        The runtime calls this before the worker starts, with the saver shared by every project
        (``AsyncPostgresSaver`` when ``PIPELINE_CHECKPOINTER=postgres``). Without it the graph
        keeps its own in-memory saver. The legacy engine has no graph: ``ValueError``.
        """

        if self.engine != "langgraph":
            raise ValueError("the legacy engine has no graph, so it can not use a checkpointer")
        self._graph_runner.use_checkpointer(checkpointer)

    @property
    def _budget_paused(self) -> bool:
        return self.budget_guard.paused

    @_budget_paused.setter
    def _budget_paused(self, value: bool) -> None:
        self.budget_guard.paused = value

    def is_budget_paused(self) -> bool:
        """Whether enqueueing is currently paused due to a budget ceiling.

        Consults the sticky ``_budget_paused`` flag and, defensively, the
        tracker's current status (in case spend crossed a limit out-of-band).
        """

        if self._budget_paused:
            return True
        if self._usage_tracker is not None:
            return self._usage_tracker.budget_status(self.project_id).exceeded
        return False

    # -- human-in-the-loop approval gate (task 17) ----------------------------

    def is_awaiting_approval(self, task_id: str) -> bool:
        """Whether ``task_id`` is currently paused at an approval gate."""

        return task_id in self._approval_gates

    def running_task_ids(self) -> frozenset[str]:
        """Tasks being processed right now (including one paused at its gate)."""

        return frozenset(self._running)

    def awaiting_task_ids(self) -> frozenset[str]:
        """Tasks paused at an approval gate right now."""

        return frozenset(self._awaiting)

    def approve(self, task_id: str) -> bool:
        """Resume a task paused at an approval gate (task 17).

        Records an *approve* decision and wakes the paused pipeline worker so it
        continues past the gate (on to QA, or to done). Thread-safe: the REST
        approve endpoint runs in a worker thread, so the event is set on the
        orchestrator's loop with ``call_soon_threadsafe``.

        Returns ``True`` when a matching gate was found, ``False`` otherwise
        (e.g. the task is not currently awaiting approval).
        """

        return self._resolve_gate(task_id, "approve", "")

    def reject(self, task_id: str, note: str = "") -> bool:
        """Reject a task paused at an approval gate, routing it to rework (task 17).

        Records a *reject* decision plus a reviewer ``note`` and wakes the paused
        worker, which then increments ``rework_count`` and re-runs SWE with the
        note as context (respecting ``max_reworks``). Thread-safe like
        :meth:`approve`.

        Returns ``True`` when a matching gate was found, ``False`` otherwise.
        """

        return self._resolve_gate(task_id, "reject", note or "")

    def _resolve_gate(self, task_id: str, decision: str, note: str) -> bool:
        # Pop the gate as we record the decision so the task stops counting as
        # "awaiting approval" immediately — before the worker has resumed. This
        # prevents a second decision (or a poller) from re-resolving the same
        # gate, and lets callers reliably wait for the *next* gate on rework.
        event = self._approval_gates.pop(task_id, None)
        if event is None:
            return False
        self._awaiting.pop(task_id, None)
        self._approval_decisions[task_id] = (decision, note)
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(event.set)
        else:
            event.set()
        return True

    def snapshot(self) -> dict:
        """Current pipeline state, for the initial WebSocket push."""

        snap = {
            "project_id": self.project_id,
            "stations": {k: dict(v) for k, v in self.station_states.items()},
            "queue_size": self.queue_size,
            "done_count": self.done_count,
            "failed_count": self.failed_count,
            "budget_paused": self.is_budget_paused(),
            # Tasks currently paused at a human approval gate (task 17).
            "awaiting_approval": [dict(v) for v in self._awaiting.values()],
        }
        if self._usage_tracker is not None:
            snap["usage"] = self._usage_tracker.project_usage(self.project_id).to_dict()
        return snap

    # -- worker lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Start the worker loop on the running event loop."""

        if self._worker is not None and not self._worker.done():
            return
        self._loop = asyncio.get_running_loop()
        self._worker = self._loop.create_task(
            self._worker_loop(), name=f"pipeline:{self.project_id}"
        )
        logger.info("Pipeline worker started for project %s", self.project_id)

    async def stop(self) -> None:
        """Cancel the worker loop and wait for it to finish."""

        if self._worker is None:
            return
        self._worker.cancel()
        try:
            await self._worker
        except asyncio.CancelledError:
            pass
        self._worker = None
        logger.info("Pipeline worker stopped for project %s", self.project_id)

    async def _worker_loop(self) -> None:
        while True:
            if self._resume_first:
                await self._resume_restored(self._resume_first.pop(0))
                continue
            _, _, task = await self._queue.get()
            self.taken = task
            try:
                if self._task_repo is not None:
                    async with self._take_lock:
                        refreshed = await self._refresh_from_store(task)
                    if refreshed is None:
                        continue  # the finally below still marks the queue item done
                    task = refreshed
                await self.process_task(task)
            except asyncio.CancelledError:
                raise
            except Exception:  # Requirement 6.5: one bad task never kills the loop.
                logger.exception(
                    "Unexpected pipeline error on task %s (project %s)",
                    task.id,
                    self.project_id,
                )
                await self._fail_task(task, "internal pipeline error")
                await self._apply_pending_after_task()
            finally:
                self.taken = None
                self._queue.task_done()

    async def _resume_restored(self, task: Task) -> None:
        """Run a task restored after a restart to the end (same error isolation as the queue)."""

        try:
            await self.process_task(task)  # the graph goes on from the task's checkpoint
        except asyncio.CancelledError:
            raise
        except Exception:  # Requirement 6.5: one bad task never kills the loop.
            logger.exception("Unexpected pipeline error on restored task %s (project %s)",
                             task.id, self.project_id)
            await self._fail_task(task, "internal pipeline error")
            await self._apply_pending_after_task()

    async def restore_gate(self, task: Task) -> bool:
        """Restart recovery (plan D7): pick up ``task`` where it waits at its approval gate.

        ``task`` is the task as stored (``awaiting_approval``). If the checkpointer still holds
        its graph stopped at the gate, the outputs it had are put back on ``task``, the gate is
        registered again (snapshot, approve and reject work at once) without writing a status or
        emitting an event (``task:awaiting_approval`` is not sent again, E5), and the worker
        will resume it before anything in the queue. Returns ``False`` when there is nothing to
        resume (legacy engine, an in-memory checkpointer that died with the old process, or a
        graph that never got to the gate); the caller then fails the task.
        """

        if self.engine != "langgraph":
            return False
        # The line the task was running on is kept in its checkpoint (plan 10.1); a line that is
        # gone can not resume it.
        lineup = await self._graph_runner.gate_line(task, self._lines, self.default_pipeline_id)
        if lineup is None:
            return False
        other = None if lineup.pipeline_id == self.default_pipeline_id else lineup
        station = await self._graph_runner.restore_gate(task, other)
        if station is None:
            return False
        self._task_lines[task.id] = lineup.pipeline_id
        self._gate_register(task, station)
        self._resume_first.append(task)
        return True

    async def restore_interrupted(self, task: Task, since: datetime | None = None) -> tuple[str, bool] | None:
        """Restart recovery (plan section 12, phase 2b): pick up ``task`` at the station it was in.

        ``task`` is stored as ``in_progress``. If its checkpoint says a station comes next, the
        outputs it had are put back on it and the worker runs it before anything in the queue, from
        that station on. Returns the station and whether it has to run again (``False``: its answer
        was already stored, only the step's checkpoint was missing), or ``None`` when there is
        nothing to go on from; the caller then fails the task. ``since`` is when the task's open run
        started: an older checkpoint belongs to another run.
        """

        if self.engine != "langgraph":
            return None
        lineup = await self._graph_runner.gate_line(task, self._lines, self.default_pipeline_id)
        if lineup is None:
            return None
        other = None if lineup.pipeline_id == self.default_pipeline_id else lineup
        found = await self._graph_runner.restore_seat(task, other, since)
        if found is None:
            return None
        self._task_lines[task.id] = lineup.pipeline_id
        self._resuming.add(task.id)
        self._resume_first.append(task)
        return found

    async def _refresh_from_store(self, task: Task) -> Task | None:
        """DB mode: re-read a queued task just before it starts (plan D24).

        The queue holds the object from enqueue time, but the content of a pending task may
        have changed since (a tasks.yaml edit imported in the meantime). Returns the task as
        the database has it now, or ``None`` when it is gone or no longer pending (then the
        worker skips it silently). A task already in the queue keeps its queue position even
        if its priority was edited; only what it contains is refreshed.
        """

        fresh = await self._task_repo.get(self.project_id, task.id)
        if fresh is None:
            logger.info("Task %s is no longer in the database; skipping it (project %s)",
                        task.id, self.project_id)
            return None
        if fresh.status is not Status.PENDING:
            logger.info("Task %s is %s in the database, not pending; skipping it (project %s)",
                        task.id, fresh.status.value, self.project_id)
            return None
        return fresh

    # -- task processing --------------------------------------------------------

    async def process_task(self, task: Task) -> Task:
        """Run one task through PM -> SWE -> QA including the rework loop.

        Exposed publicly so tests can drive a single task without the queue.
        """

        if self._run_lock is None:
            return await self._process_task(task)
        async with self._run_lock:
            return await self._process_task(task)

    async def _process_task(self, task: Task) -> Task:

        # A lineup change that waited for the previous task is applied before this one starts,
        # except for a task resumed after a restart (at its gate or in a station): its checkpoint
        # belongs to the graph it started on.
        if task.id not in self._gate_events and task.id not in self._resuming:
            await self._apply_pending_lineup()
        pid = self._task_lines.get(task.id)
        if pid not in self._lines:
            pid, warning = self.line_for(task)
            if warning:
                logger.warning("Task %s of project %s: %s", task.id, self.project_id, warning)
        self._task_lines[task.id] = pid
        self.current_pipeline_id = self._last_pipeline_id = pid
        self.in_flight_task_id = task.id
        self._running.add(task.id)
        try:
            result = await self._run_engine(task, pid)
        finally:
            self._running.discard(task.id)
            self._resuming.discard(task.id)
            self._task_lines.pop(task.id, None)
            self.current_pipeline_id = None
            if self.in_flight_task_id == task.id:
                self.in_flight_task_id = None
        # task:completed / task:failed is out: a change that waited for this task applies now,
        # not when the next task starts (AC18, 2026-11-24). On an exception the caller fails
        # the task first and then calls _apply_pending_after_task itself.
        await self._apply_pending_after_task()
        return result

    async def _run_engine(self, task: Task, pid: str) -> Task:
        """The work itself, on line ``pid`` (a session line has its own, core/session)."""

        if self.engine != "langgraph":
            return await self._process_task_legacy(task)
        # The default line runs on the runner's own lineup; another line on its own graph.
        other = None if pid == self.default_pipeline_id else self._lines[pid]
        # The prompt notes of this task's line (plan 10.2a E-a): an agent seated on two
        # lines is told about the execution station only on the line that has one.
        self._set_execution_modes(other or self._graph_runner.lineup)
        return await (self._graph_runner.run(task) if other is None else self._graph_runner.run(task, other))

    async def _apply_pending_after_task(self) -> None:
        """Apply a deferred lineup change once the line is free (plan D17, 2026-11-24 ruling).

        The line is not free while another task is in flight or a task restored at its gate
        still waits to be resumed (its checkpoint belongs to the current graph). A failure is
        logged and the change stays pending; the next ``process_task`` start tries again.
        """

        if not self._pending_lineups or self.in_flight_task_id is not None or self._resume_first:
            return
        try:
            await self._apply_pending_lineup()
        except Exception:
            logger.exception("Could not apply the pending lineup of project %s at task end",
                             self.project_id)

    async def _start_task(self, task: Task) -> None:
        """Announce a task (``task:created``) and mark it in progress."""

        await self._emit(
            EVENT_TASK_CREATED,
            {"task": self._task_summary(task), "queue_size": self.queue_size},
        )
        await self._set_task_status(task, Status.IN_PROGRESS)

    def _build_swe_context(self, task: Task, reject_note: str | None) -> dict:
        """Context handed to SWE: PM plan, QA's last report, reviewer feedback."""

        swe_context = {"pm_output": task.pm_output}
        if task.qa_output is not None:
            swe_context["qa_output"] = task.qa_output
        if reject_note:
            # A human rejected the previous attempt: hand the note to SWE so
            # the rework is guided by the reviewer's feedback (task 17).
            swe_context["approval_feedback"] = reject_note
        return swe_context

    async def _complete_task(self, task: Task, deliverables: list[str]) -> Task:
        """Mark a task done, count it, and broadcast ``task:completed``."""

        await self._set_task_status(task, Status.DONE)
        self.done_count += 1
        await self._emit(
            EVENT_TASK_COMPLETED,
            {
                "task": self._task_summary(task),
                "done_count": self.done_count,
                "deliverables": deliverables,
            },
        )
        logger.info("Task %s completed (project %s)", task.id, self.project_id)
        return task

    async def _process_task_legacy(self, task: Task) -> Task:
        """The original ``while`` loop implementation of :meth:`process_task`."""

        await self._start_task(task)

        # Deliverable file paths (relative to the project) accumulated as each
        # station succeeds, reported on task:completed so the UI/API can offer
        # them for download (Requirement: users must obtain the deliverables).
        deliverables: list[str] = []

        # Station 1: PM analyses the task (Requirement 6.1).
        pm_result = await self._run_station(STATION_PM, task, context=None)
        if not pm_result.success:
            return await self._fail_task(task, pm_result.error or "PM agent failed")
        task.pm_output = pm_result.output
        deliverables += await self._persist_deliverable(
            task, STATION_PM, pm_result.output
        )

        # Stations 2+3: SWE implements, QA verifies, with rework on QA failure
        # (Requirements 6.2, 6.3, 6.4). A human approval gate can pause the flow
        # after SWE or after QA passes (task 17); a rejection re-enters the same
        # rework loop, feeding the reviewer's note back to SWE.
        reject_note: str | None = None
        while True:
            swe_context = self._build_swe_context(task, reject_note)
            swe_result = await self._run_station(STATION_SWE, task, swe_context)
            if not swe_result.success:
                return await self._fail_task(
                    task, swe_result.error or "SWE agent failed"
                )
            task.swe_output = swe_result.output
            reject_note = None
            deliverables += await self._persist_deliverable(
                task, STATION_SWE, swe_result.output
            )

            # Approval gate after SWE (task 17): pause before QA verifies.
            if task.approval is Approval.AFTER_SWE:
                decision, note = await self._await_approval(task, STATION_SWE)
                if decision == "reject":
                    failed = await self._enter_rework(
                        task, "Rejected at approval gate (after SWE)"
                    )
                    if failed is not None:
                        return failed
                    reject_note = note
                    continue

            qa_context = {
                "swe_output": task.swe_output,
                "pm_output": task.pm_output,
            }
            qa_result = await self._run_station(STATION_QA, task, qa_context)
            if not qa_result.success:
                return await self._fail_task(task, qa_result.error or "QA agent failed")
            task.qa_output = qa_result.output
            deliverables += await self._persist_deliverable(
                task, STATION_QA, qa_result.output
            )

            if QAAgent.is_pass(task.qa_output):
                # Approval gate after QA (task 17): pause before marking done.
                if task.approval is Approval.AFTER_QA:
                    decision, note = await self._await_approval(task, STATION_QA)
                    if decision == "reject":
                        failed = await self._enter_rework(
                            task, "Rejected at approval gate (after QA)"
                        )
                        if failed is not None:
                            return failed
                        reject_note = note
                        continue
                break

            # QA failed the work: rework, bounded by max_reworks.
            failed = await self._enter_rework(
                task, f"QA still failing after {task.max_reworks} reworks"
            )
            if failed is not None:
                return failed

        return await self._complete_task(task, deliverables)

    async def _run_station(
        self, station: str, task: Task, context: dict | None, *, on_token=None
    ) -> AgentResult:
        """Run one agent station in a thread and report its state transitions.

        ``on_token`` (plan D15) is handed to ``agent.run`` only when given, so an agent (or a test
        double) without the parameter is called exactly as before.
        """

        agent = self._agents[station]
        self._set_station(station, "working", task)
        await self._emit(
            EVENT_STATION_UPDATE,
            {
                "station": station,
                "status": "working",
                "task": self._task_summary(task),
            },
        )

        # Agent.run is synchronous (blocking LLM I/O): run it off-loop.
        if on_token is None:
            result = await asyncio.to_thread(agent.run, task, context, self.project_path)
        else:
            result = await asyncio.to_thread(agent.run, task, context, self.project_path, on_token=on_token)

        self._set_station(station, "idle", None)
        await self._emit(
            EVENT_STATION_UPDATE,
            {
                "station": station,
                "status": "done" if result.success else "error",
                "task": self._task_summary(task),
                "success": result.success,
                "error": result.error,
                "execution_time": result.execution_time,
            },
        )
        await self._record_usage(task, result)
        return result

    async def _record_usage(self, task: Task, result: AgentResult) -> None:
        """Record this station's LLM usage, emit ``usage:update``, guard budget.

        No-ops when no tracker is wired or the agent reported no token usage
        (e.g. a client that does not surface usage). After recording, an
        accumulated-spend snapshot is broadcast and the budget is re-checked
        (task 16).
        """

        if self._usage_tracker is None:
            return
        if result.input_tokens == 0 and result.output_tokens == 0:
            return

        # Written to the store off the event loop, before usage:update goes out (plan D20).
        record = await self._usage_tracker.arecord(
            project_id=self.project_id,
            task_id=task.id,
            provider=result.provider,
            model=result.llm_model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )
        await self._usage_recorded(task, record)

    async def _usage_recorded(self, task: Task, record: UsageRecord) -> None:
        """Announce a record that was just counted and look at the budgets."""

        task_usage = self._usage_tracker.task_usage(self.project_id, task.id)
        project_usage = self._usage_tracker.project_usage(self.project_id)
        await self._emit(
            EVENT_USAGE_UPDATE,
            {
                "task_id": task.id,
                "task": self._task_summary(task),
                "record": record.to_dict(),
                "task_usage": task_usage.to_dict(),
                "project_usage": project_usage.to_dict(),
                "daily_cost": self._usage_tracker.daily_cost(),
            },
        )
        await self._check_budget()

    async def _check_budget(self) -> None:
        """Pause enqueueing and emit a critical alert when a budget is crossed.

        The critical ``devops:alert`` fires only on the transition into the
        paused state, so a run that keeps spending after the ceiling does not
        spam identical alerts (task 16).
        """

        status = self.budget_guard.trip(self._usage_tracker, self.project_id)
        if status is None:  # not crossed, or another line of the project already paused it
            return
        logger.warning(
            "Budget ceiling crossed for project %s: %s",
            self.project_id,
            status.message,
        )
        await self._emit(
            EVENT_DEVOPS_ALERT,
            {
                "level": AlertLevel.CRITICAL.value,
                "message": status.message,
                "metric": "budget",
                "value": status.spend,
            },
        )

    async def deliverable_base(self, task: Task) -> int | None:
        """DB mode: the sequence number the files of ``task``'s new run follow on from (Task 52).

        ``None`` in file mode, which keeps numbering from what is on disk at each write.
        """

        if self._task_repo is None or not self._write_deliverables:
            return None
        try:
            return await asyncio.to_thread(last_sequence, self.project_path, task.id)
        except OSError:  # deliverables never break the pipeline: number them the old way
            logger.exception("Can not read the deliverables of task %s (project %s)", task.id, self.project_id)
            return None

    async def _persist_deliverable(
        self, task: Task, station: str, content: str | None, name_suffix: str = "", *, sequence: int | None = None
    ) -> list[str]:
        """Write a station's output to disk and return the project-relative paths.

        File I/O is run off-loop. Persisting deliverables must never break the
        pipeline, so any failure is logged and treated as "no files written". With ``sequence`` the
        file names are fixed, so a station that runs again replaces its own files (Task 52).
        """

        if not self._write_deliverables or content is None:
            return []
        agent = self._agents[station]
        try:
            args = (self.project_path, task.id, agent.name + name_suffix, content)
            if sequence is None:
                paths = await asyncio.to_thread(write_deliverable, *args)
            else:
                paths = await asyncio.to_thread(write_deliverable_at, *args, sequence)
        except OSError:  # pragma: no cover - defensive I/O guard
            logger.exception(
                "Failed to write deliverable for task %s at station %s (project %s)",
                task.id,
                station,
                self.project_id,
            )
            return []
        return [self._relative_path(p) for p in paths]

    def _relative_path(self, path: Path) -> str:
        """Return ``path`` relative to the project root when possible."""

        try:
            return str(path.relative_to(self.project_path))
        except ValueError:  # pragma: no cover - path outside project
            return str(path)

    async def _enter_rework(
        self, task: Task, fail_reason: str, station: str = STATION_SWE
    ) -> Task | None:
        """Increment the rework counter and emit a rework event.

        Shared by the QA-failure path and the approval-rejection path (task 17).
        Returns the (already-failed) task when the rework ceiling is exceeded so
        the caller can ``return`` it; returns ``None`` when the task should be
        reworked (the caller then re-runs SWE). ``station`` is the seat the work
        goes back to (a custom lineup may send it to another make seat, plan D17).
        """

        task.rework_count += 1
        if self._task_repo is not None:
            # DB mode: store every rework, so a reload or a restart sees the real count
            # (tasks.yaml keeps no rework_count, file mode writes nothing here).
            await self._task_repo.set_rework_count(self.project_id, task.id, task.rework_count)
        if task.rework_count > task.max_reworks:
            return await self._fail_task(task, fail_reason)
        logger.info(
            "Task %s sent back to %s for rework %d/%d (project %s)",
            task.id,
            station.upper(),
            task.rework_count,
            task.max_reworks,
            self.project_id,
        )
        await self._emit(
            EVENT_STATION_UPDATE,
            {
                "station": station,
                "status": "rework",
                "task": self._task_summary(task),
            },
        )
        return None

    async def _await_approval(self, task: Task, station: str) -> tuple[str, str]:
        """Pause the pipeline at a human approval gate and wait for a decision.

        Sets the task's status to ``awaiting_approval`` (persisted to
        ``tasks.yaml`` and broadcast so the UI can render the gate), then blocks
        on an :class:`asyncio.Event` until :meth:`approve` or :meth:`reject`
        resolves it. Returns ``(decision, note)`` where ``decision`` is
        ``"approve"`` or ``"reject"`` (task 17).

        Composed of three steps (:meth:`_gate_enter`, :meth:`_gate_wait`,
        :meth:`_gate_exit`) so another engine can run them as separate steps.
        """

        await self._gate_enter(task, station)
        decision, note = await self._gate_wait(task)
        await self._gate_exit(task, station, decision, note)
        return decision, note

    async def _gate_enter(self, task: Task, station: str) -> None:
        """Register the gate and announce it (first half of the approval gate)."""

        # The summary is taken before the status flips, as it always was.
        summary = self._task_summary(task)
        try:
            # Persist ``awaiting_approval`` first and register the gate only
            # afterwards: anyone who sees the gate registered (is_awaiting_approval,
            # snapshot, approve) can then rely on tasks.yaml already saying so.
            await self._set_task_status(task, Status.AWAITING_APPROVAL)
            self._gate_register(task, station, summary)
            await self._emit(
                EVENT_TASK_AWAITING_APPROVAL,
                {
                    "task": self._task_summary(task),
                    "station": station,
                    "approval": self._gate_approval(task),
                },
            )
        except BaseException:
            # Cancelled (e.g. stop()) or failed after the gate was registered
            # but before anyone waits on it: nothing else would clear it.
            self._discard_gate(task.id)
            raise
        logger.info(
            "Task %s paused at approval gate after %s (project %s)",
            task.id,
            station,
            self.project_id,
        )

    def _gate_register(self, task: Task, station: str, summary: dict | None = None) -> None:
        """Register a gate and show the station waiting; no status write, no event.

        Used by :meth:`_gate_enter` and, after a restart, by :meth:`restore_gate`.
        """

        event = asyncio.Event()
        self._approval_gates[task.id] = event
        self._gate_events[task.id] = event
        self._awaiting[task.id] = {
            "task": summary if summary is not None else self._task_summary(task),
            "station": station,
            "approval": self._gate_approval(task),
        }
        self._set_station(station, "awaiting_approval", task)

    def _gate_approval(self, task: Task) -> str:
        """Which gate this is, as the events and the snapshot name it."""

        return task.approval.value

    def _discard_gate(self, task_id: str) -> None:
        """Forget every trace of a task's gate (cancellation / failure cleanup)."""

        self._gate_events.pop(task_id, None)
        self._approval_gates.pop(task_id, None)
        self._awaiting.pop(task_id, None)
        self._approval_decisions.pop(task_id, None)

    async def _gate_wait(self, task: Task) -> tuple[str, str]:
        """Block until the gate is resolved; return ``(decision, note)``."""

        event = self._gate_events[task.id]
        try:
            await event.wait()
        finally:
            # Normally already removed by _resolve_gate; pop defensively in case
            # the wait was cancelled (e.g. pipeline shutdown) before a decision.
            self._gate_events.pop(task.id, None)
            self._approval_gates.pop(task.id, None)
            self._awaiting.pop(task.id, None)

        return self._approval_decisions.pop(task.id, ("approve", ""))

    async def _gate_exit(
        self, task: Task, station: str, decision: str, note: str
    ) -> None:
        """Resume after a decision (second half of the approval gate)."""

        self._set_station(station, "idle", None)
        # Resume: the task is in progress again until the next state change.
        await self._set_task_status(task, Status.IN_PROGRESS)

        if decision == "reject":
            await self._emit(
                EVENT_TASK_REJECTED,
                {"task": self._task_summary(task), "note": note, "station": station},
            )
        else:
            await self._emit(
                EVENT_TASK_APPROVED,
                {"task": self._task_summary(task), "station": station},
            )
        logger.info(
            "Task %s %s at approval gate (project %s)",
            task.id,
            "rejected" if decision == "reject" else "approved",
            self.project_id,
        )

    async def _fail_task(self, task: Task, reason: str) -> Task:
        """Mark a task failed, write it back, and broadcast the failure."""

        await self._set_task_status(task, Status.FAILED)
        self.failed_count += 1
        await self._emit(
            EVENT_TASK_FAILED,
            {
                "task": self._task_summary(task),
                "reason": reason,
                "failed_count": self.failed_count,
            },
        )
        logger.warning(
            "Task %s failed (project %s): %s", task.id, self.project_id, reason
        )
        return task

    # -- helpers -----------------------------------------------------------------

    def _set_station(self, station: str, status: str, task: Task | None) -> None:
        pid = (self._task_lines.get(task.id) if task is not None else None) or self.current_pipeline_id
        states = self._stations.setdefault(pid or self.default_pipeline_id, {})
        states[station] = {
            "status": status,
            "task_id": task.id if task is not None else None,
            "task_title": task.title if task is not None else None,
        }

    async def _set_task_status(self, task: Task, status: Status) -> None:
        task.status = status
        task.updated_at = datetime.now()
        if self._task_repo is not None:
            # DB mode: the repository is the source of truth; tasks.yaml is left alone.
            # (An unknown task id returns False, like a TODO.md task in file mode.)
            await self._task_repo.set_status(self.project_id, task.id, status)
        elif self._write_status:
            # File mode: tasks.yaml is the source of truth. This call must keep going through
            # the module-level name ``write_task_status``: the characterization tests
            # monkeypatch it to record the write sequence. TODO.md-sourced tasks simply
            # have no matching entry and write_task_status returns False.
            await asyncio.to_thread(
                write_task_status, self.project_path, task.id, status
            )

    def _task_summary(self, task: Task) -> dict:
        return {
            "id": task.id,
            "title": task.title,
            "priority": task.priority.value,
            "status": task.status.value,
            "rework_count": task.rework_count,
        }

    @property
    def has_live_listener(self) -> bool:
        return self._on_live_event is not None

    async def _emit_live(self, event: str, data: dict) -> None:
        """Invoke the live-channel callback (plan D16), awaiting it when async; never raise."""

        if self._on_live_event is None:
            return
        try:
            result = self._on_live_event(event, data)
            if inspect.isawaitable(result):
                await result
        except Exception:  # pragma: no cover - defensive
            logger.exception("Pipeline live-event callback raised for %s", event)

    async def _emit(self, event: str, data: dict) -> None:
        """Invoke the event callback, awaiting it when async; never raise."""

        if self._on_event is None:
            return
        try:
            result = self._on_event(event, data)
            if inspect.isawaitable(result):
                await result
        except Exception:  # pragma: no cover - defensive
            logger.exception("Pipeline event callback raised for %s", event)
