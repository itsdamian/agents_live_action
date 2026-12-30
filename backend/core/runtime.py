"""Factory runtime: wires every core component together for one process.

The :class:`FactoryRuntime` owns the moving parts the API layer needs to talk
to:

* a fresh project scan on every query (Requirement 1.4),
* per-project :class:`~core.pipeline.PipelineOrchestrator` instances built from
  the project's agent YAML configs (auto-created when missing, Requirement 2.2),
* per-project :class:`~core.task_watcher.TaskWatcher` instances feeding the
  orchestrators (Requirement 5.4),
* one global :class:`~agents.devops_agent.DevOpsAgent` monitor whose alerts are
  broadcast to every connected client (Requirement 2.5),
* the shared :class:`~core.ws_manager.WSManager` used by the WebSocket layer.

Projects dropped into ``projects/`` after startup are picked up lazily: the
first API/WS access to an unknown project id calls :meth:`ensure_project`,
which bootstraps its agents, orchestrator, and watcher on the spot.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import config
from agents.base_agent import BaseAgent
from agents.custom_agent import CustomAgent, custom_agent_config
from agents.devops_agent import DevOpsAgent, DevOpsAlert, EVENT_DEVOPS_ALERT
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.run_agent import RunAgent
from agents.swe_agent import SWEAgent
from core.agent_config import (
    DEFAULT_AGENT_CONFIGS,
    create_default_agents,
    load_agent_configs,
)
from core.execution import templates as exec_templates
from core.execution.runner_client import FakeRunner, RemoteRunner, Runner, RunnerError, build_runner
from core.execution.settings import ExecutionSettings, ExecutionSettingsError, parse_execution_settings
from core.execution.settings_yaml import import_execution_file
from core.llm_client import LLMClient, get_llm_client
from core.llm_selection import key_present, model_options, resolve_llm
from core.import_service import ImportService
from core.lineup_yaml import LineupImportError, export_yaml, import_from_agent_files, parse_import
from core.pipeline import (
    EVENT_AGENT_LEFT,
    EVENT_AGENT_PHASE,
    EVENT_PIPELINE_REMOVED,
    EVENT_TASK_CREATED,
    PipelineOrchestrator,
)
from core.project_pipelines import ProjectPipelines
from core.session.changes import DIFF_LINES, ChangesError, show
from core.session.notes import NoteBook, Pick
from core.session.orchestrator import SessionOrchestrator
from core.session.prompts import roles
from core.session.service import MOCK_MODEL, SessionService
from core.project_scanner import (
    DEFAULT_PROJECTS_DIR,
    detect_structure,
    scan_projects,
)
from core.project_migration import migrate_project
from core.stores import (
    SESSION_OVER,
    AgentRecord,
    ImportRepository,
    LineupRepository,
    PipelineRecord,
    ProjectRepository,
    ProposalRepository,
    RunRepository,
    NoteRepository,
    SessionRepository,
    TaskRepository,
    UsageRepository,
)
from core.event_bus import EventBus, InProcessEventBus
from core.history_view import LiveState, build_history, count_statuses, task_runs_view
from core.task_history import DEFAULT_SEATS, HistoryRecorder, TrackerUsage
from core.task_importer import TaskImporter
from core.task_watcher import TaskWatcher, parse_tasks_yaml, parse_todo_md
from core.usage_tracker import UsageStore, UsageTracker
from core.ws_manager import WSManager
from models.staffing import LEAVING
from models.agent import AgentConfig
from models.lineup import (
    AGENT_ID_RE,
    MAX_PIPELINES,
    BUILTIN_SEATS,
    DEFAULT_LINEUP,
    DEFAULT_PIPELINE_ID,
    DEFAULT_PIPELINE_NAME,
    MAX_CUSTOM_AGENTS,
    RESERVED_IDS,
    AgentView,
    InvalidLineup,
    Lineup,
    Seat,
    derive_agent_id,
    lineup_errors,
    sandbox_effective_llm,
    validate_agent_fields,
    validate_llm_choice,
    validate_llm_for_kind,
    validate_route,
)
from models.project import Project
from models.session_line import BUDGET_MAX, LEAD_ID, session_lineup, session_settings, validate_mode, validate_session
from models.task import Approval, Priority, Status, Task

logger = logging.getLogger(__name__)

# Pipeline station agent classes keyed by their canonical config name.
_PIPELINE_AGENT_CLASSES = {
    "PM_agent": PMAgent,
    "SWE_agent": SWEAgent,
    "QA_agent": QAAgent,
}

# How many recent DevOps alerts are kept for the initial WS snapshot.
_ALERT_HISTORY = 20

# Pipeline events after which a task's stored status has (just) changed; in DB mode the
# runtime re-reads the project's tasks for its snapshot cache when one of them is forwarded.
_TASK_STATE_EVENTS = frozenset(
    {
        "task:created",
        "task:awaiting_approval",
        "task:approved",
        "task:rejected",
        "task:completed",
        "task:failed",
    }
)

# Events after which the usage records kept by a failed write are written first, so the history
# recorder, which re-sums a run's cost from the store on them, sees every call (plan D20).
_USAGE_SUM_EVENTS = frozenset({"usage:update", "task:completed", "task:failed"})
_TASK_END_EVENTS = frozenset({"task:completed", "task:failed"})
EVENT_TASK_CANCELLED = "task:cancelled"  # a to-do task taken back before it started (plan section 17, O2)
EVENT_LLM_UPDATED = "llm:updated"  # live channel (plan D21, §6.3)
_SETTINGS_FIELDS = frozenset({"llm"})

# Built-in seats by id, and the agent config file each built-in is made from.
_BUILTIN_SEAT = {seat.id: seat for seat in BUILTIN_SEATS}
_BUILTIN_CONFIG = {"pm": "PM_agent", "swe": "SWE_agent", "qa": "QA_agent"}

REASON_INTERRUPTED = "interrupted by restart"
REASON_GATE_LOST = "gate lost after restart"


class ProjectInitFailedError(RuntimeError):
    """DB mode: the project's startup failed, so its worker is not running and it takes no new work."""

    def __init__(self, project_id: str) -> None:
        # Plan §7: the API returns this text as the 503 ``detail``, so it is Traditional Chinese.
        super().__init__(
            f"專案 {project_id} 在資料庫初始化失敗，無法執行任務；請查看伺服器 log 後重新啟動伺服器再試"
        )
        self.project_id = project_id


class LineupRequestError(Exception):
    """A lineup REST request that can not be done: HTTP ``status``, a Chinese ``detail`` and the
    ``errors`` (``{"field", "message"}``) when there are any. Nothing was changed."""

    def __init__(self, status: int, detail: str, errors: list[dict] | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.errors = errors


_CREATE_FIELDS = frozenset({"display_name", "duty", "prompt", "kind", "look", "llm", "id", "after", "pipeline_id"})
_UPDATE_FIELDS = frozenset({"display_name", "duty", "prompt", "kind", "look", "llm"})
_BUILTIN_UPDATE_FIELDS = frozenset({"prompt", "llm"})
_PIPELINE_CREATE_FIELDS = frozenset({"id", "name", "seats", "route", "mode", "session"})
_PIPELINE_UPDATE_FIELDS = frozenset({"name", "seats", "route", "mode", "session"})
SWEEP_EVERY_S = 600  # what sessions left at the runner and the gateway
PIPELINE_NAME_MAX = 40


def _pipeline_field_errors(payload: dict, *, need_all: bool, was: str = "seats") -> list[dict]:
    """Shape errors of a line's ``name`` / ``seats`` (each checked when present or required) and of its mode
    (``was``: the one it has now)."""

    mode = payload.get("mode", was)
    errors = validate_mode(mode)
    if mode == "session":
        errors += validate_session(payload.get("session"))
        if "seats" in payload:
            errors.append({"field": "seats", "message": "session 線由 lead 分工，沒有座位可以設定"})
    elif payload.get("session") is not None:
        errors.append({"field": "session", "message": "只有 mode 是 session 的線才有 session 設定"})
    if need_all or "name" in payload:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > PIPELINE_NAME_MAX:
            errors.append({"field": "name", "message": f"線的名稱要 1–{PIPELINE_NAME_MAX} 個字"})
    if mode != "session" and (need_all or was != mode or "seats" in payload):
        seats = payload.get("seats")
        if not isinstance(seats, list) or not all(isinstance(x, str) for x in seats):
            errors.append({"field": "seats", "message": "seats 必須是 agent id 的清單"})
    return errors
_KEY_FIELD_ERROR = {"field": "api_key_env", "message": "不接受 api_key_env：金鑰的環境變數由 provider 決定"}


def _field_errors(payload: dict, allowed: frozenset) -> list[dict]:
    errors = [dict(_KEY_FIELD_ERROR)] if "api_key_env" in payload else []
    unknown = sorted(set(payload) - allowed - {"api_key_env"})
    if unknown:
        errors.append({"field": unknown[0], "message": f"不認得的欄位：{'、'.join(map(str, unknown))}"})
    return errors


class _ProjectLock:
    """The per-project write lock; the asyncio task holding it may enter it again.

    The cleanup after a lineup is applied (``_finish_leaving``) takes it, and it runs both from
    the worker (a task ended: the lock is not held) and inside an API write that applied the
    lineup at once (the lock is held by that same asyncio task).
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task | None = None
        self._depth = 0

    async def __aenter__(self) -> "_ProjectLock":
        task = asyncio.current_task()
        if task is not None and self._owner is task:
            self._depth += 1
            return self
        await self._lock.acquire()
        self._owner, self._depth = task, 1
        return self

    async def __aexit__(self, *exc_info) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
            self._lock.release()


class FactoryRuntime:
    """Owns and coordinates scanners, orchestrators, watchers, and monitors."""

    def __init__(
        self,
        projects_dir: str | Path | None = None,
        *,
        task_store: str | None = None,
        task_repo: TaskRepository | None = None,
        run_repo: RunRepository | None = None,
        project_repo: ProjectRepository | None = None,
        usage_store: UsageStore | None = None,
        usage_repo: UsageRepository | None = None,
        lineup_repo: LineupRepository | None = None,
        checkpointer=None,
        event_bus: EventBus | None = None,
        runner: Runner | None = None,
        import_repo: ImportRepository | None = None,
        proposal_repo: ProposalRepository | None = None,
        session_repo: SessionRepository | None = None,
        session_data: str | Path | None = None,
        note_repo: NoteRepository | None = None,
    ) -> None:
        """Args beyond ``projects_dir`` are for DB mode (``TASK_STORE=db``).

        ``task_store`` defaults to the ``TASK_STORE`` environment variable (``file``).
        In DB mode the repositories are normally built from ``DATABASE_URL`` during
        :meth:`startup`; tests inject in-memory ones instead.

        ``checkpointer`` (DB mode, graph engine) is a LangGraph checkpoint saver shared by every
        project's graph (plan D7). Normally ``None``: with ``PIPELINE_CHECKPOINTER=postgres``
        the runtime opens an ``AsyncPostgresSaver`` on ``DATABASE_URL`` before the first project
        starts (and shutdown closes it); otherwise each graph keeps its own in-memory saver.
        Tests inject one to survive a simulated restart.

        ``event_bus`` (plan D8) is where project events leave the runtime; by default an
        :class:`~core.event_bus.InProcessEventBus`. The WebSocket delivery subscribes to it.

        ``lineup_repo`` (DB mode) holds the roster and the seats (plan D4, D17). Built from
        ``DATABASE_URL`` with the other repositories; tests that inject theirs without it run
        the default lineup from the agent YAML files, as before the lineup existed.
        """

        self.projects_dir = (
            Path(projects_dir) if projects_dir is not None else DEFAULT_PROJECTS_DIR
        )
        self.task_store = (
            config.get_task_store() if task_store is None else config.normalize_task_store(task_store)
        )
        self.task_repo = task_repo
        self.run_repo = run_repo
        self.project_repo = project_repo
        self._usage_store = usage_store
        # DB mode: what the history recorder sums a run's cost from (plan D20). Built with the
        # repositories; when tests inject theirs without it, the tracker's records stand in.
        self.usage_repo = usage_repo
        self.lineup_repo = lineup_repo
        # Importing code as a new project (plan section 8); None until startup, and in file mode.
        self.import_repo = import_repo
        self.imports: ImportService | None = None
        # Staffing proposals (plan section 8, D19); the service is built when it is first used.
        self.proposal_repo = proposal_repo
        self._staffing = None
        # Session lines (specs/claude-session-lines); None in file mode.
        self.notes = None if note_repo is None else NoteBook(note_repo)
        # Beside the projects, not in them: what sessions started from and changed.
        self._session_data = Path(session_data) if session_data is not None else self.projects_dir.parent / "session-data"
        self.sessions = None if session_repo is None else SessionService(session_repo, self._session_data)
        self._session_task: asyncio.Task | None = None
        # DB mode with a lineup repository: the roster as stored, every agent instance by id and
        # the default pipeline's name, per project (kept current by every roster change).
        self._rosters: dict[str, list[AgentRecord]] = {}
        self._agent_instances: dict[str, dict[str, BaseAgent]] = {}
        # The instances of every line other than the default, by project and line (Task 45): a line
        # runs on its own (BaseAgent is not re-entrant), built from the same roster.
        self._line_agents: dict[str, dict[str, dict[str, BaseAgent]]] = {}
        self._pipeline_names: dict[str, dict[str, str]] = {}  # project -> line id -> name
        # The project's default LLM (``projects.settings.llm``, plan D21) and every agent's
        # resolved LLM (AgentView ``effective_llm``), per project.
        self._project_llms: dict[str, object] = {}
        self._effective: dict[str, dict[str, dict]] = {}
        # Agents deleted while a task still runs on them (persisted in ``projects.settings``):
        # they stay in the roster and on the running seats until the lineup without them is
        # applied, then their rows go (plan D17, §7.1 DELETE).
        self._leaving: dict[str, set[str]] = {}
        # Snapshot ``live``: the latest agent:phase of every seat, per project (plan §6.4).
        self._live: dict[str, dict[str, dict]] = {}
        # The execution station (plan E1): per-project settings from ``projects.settings.execution``
        # and the one runner all projects share (None while RUNNER_MODE=off).
        self._executions: dict[str, ExecutionSettings] = {}
        # Pending tasks that were found on disk but deliberately not enqueued (AUTO_START_TASKS=off),
        # by project. ``start_task`` takes a task out of here and enqueues it.
        self._held: dict[str, set[str]] = {}
        self.runner: Runner | None = runner if runner is not None else self._make_runner()
        self._runner_mode = config.get_runner_mode() if runner is None else (
            "fake" if isinstance(runner, FakeRunner) else "remote")
        self._runner_ok: bool | None = None
        self._runner_task: asyncio.Task | None = None
        self.history: HistoryRecorder | None = None
        self.checkpointer = checkpointer
        self._checkpointer_stack: contextlib.AsyncExitStack | None = None  # owned saver, if opened
        self._checkpointer_lock = asyncio.Lock()
        self._usage_loaded = False  # stored usage is loaded once, before the first project starts
        self._usage_lock = asyncio.Lock()
        self._sync_engine = None  # owned, when startup built the usage store
        self._db_engine = None  # owned engine, when startup built the repositories
        self._loop: asyncio.AbstractEventLoop | None = None
        self._init_futures: dict[str, object] = {}
        self._deferred_init: list[str] = []
        self._init_failed: set[str] = set()  # projects whose DB-mode startup raised (idle until restart)
        self._project_locks: dict[str, _ProjectLock] = {}
        self._task_cache: dict[str, list[Task]] = {}
        # DB mode: the line each task ran on last (project id -> task id -> line id).
        self._task_lines: dict[str, dict[str, str]] = {}
        self.ws_manager = WSManager()
        # Every project event is published here; WebSocket clients get it as a subscriber.
        self.event_bus: EventBus = event_bus if event_bus is not None else InProcessEventBus()
        self.event_bus.subscribe(self._deliver_to_clients)
        # Shared cost tracker with budget ceilings read from the environment
        # (task 16). One tracker spans all projects so the daily budget is a
        # true system-wide guard.
        self.usage_tracker = UsageTracker(
            daily_budget_usd=config.get_daily_budget_usd(),
            project_budget_usd=config.get_project_budget_usd(),
        )
        self.orchestrators: dict[str, PipelineOrchestrator] = {}
        self.watchers: dict[str, TaskWatcher] = {}
        self.recent_alerts: deque[dict] = deque(maxlen=_ALERT_HISTORY)
        self.devops_agent: DevOpsAgent | None = None
        self._devops_task: asyncio.Task | None = None

    # -- lifecycle -------------------------------------------------------------

    async def startup(self) -> None:
        """Bootstrap every project on disk and start the global monitor."""

        self._loop = asyncio.get_running_loop()
        await self._start_runner_monitor()
        if self.task_store == "db":
            await self._open_database()
            if self.run_repo is not None:
                self.history = HistoryRecorder(
                    self.run_repo,
                    usage=self.usage_repo or TrackerUsage(self.usage_tracker),
                    seats=self.current_seats,
                    pipeline=self.current_pipeline_id,
                    line_seats=self.line_seats,
                )
            if self.import_repo is not None and self.project_repo is not None:
                self.imports = ImportService(
                    projects_dir=self.projects_dir, repo=self.import_repo, project_repo=self.project_repo,
                    open_project=self._open_imported, publish=self.ws_manager.broadcast_all)
                await self.imports.recover()

        providers = config.get_configured_providers()
        if providers:
            logger.info(
                "LLM providers configured: %s",
                ", ".join(p.name for p in providers),
            )
        else:
            logger.warning(
                "No LLM provider API key set — running in [MOCK MODE]; agents "
                "return simulated output."
            )

        daily, per_project = config.get_daily_budget_usd(), config.get_project_budget_usd()
        logger.info(
            "Spend ceilings: daily %s, per project %s",
            "none" if daily is None else f"${daily:g}",
            "none" if per_project is None else f"${per_project:g}",
        )

        self.projects_dir.mkdir(parents=True, exist_ok=True)
        for project in scan_projects(self.projects_dir):
            self.ensure_project(project.id)
        for project_id in self._deferred_init:  # DB-mode projects created before the loop existed
            self._schedule_init(project_id)
        self._deferred_init.clear()
        await self.wait_ready()  # DB mode: import, recover and enqueue before serving
        if self.sessions is not None:
            self._session_task = asyncio.create_task(self._watch_sessions(self.sessions), name="session-monitor")

        self.devops_agent = DevOpsAgent(
            on_alert=self._on_devops_alert,
            failed_task_provider=self._total_failed_tasks,
            projects_dir=self.projects_dir,
        )
        self._devops_task = asyncio.get_running_loop().create_task(
            self.devops_agent.start(), name="devops-monitor"
        )
        logger.info(
            "Factory runtime started: %d project(s) under %s",
            len(self.orchestrators),
            self.projects_dir,
        )

    async def shutdown(self) -> None:
        """Gracefully stop watchers, monitors, and pipeline workers (Req 8.6)."""

        if self.imports is not None:  # first: it may be about to start a project
            await self.imports.stop()
        if self._staffing is not None:
            await self._staffing.stop()
        for watcher in self.watchers.values():
            watcher.stop()
        self.watchers.clear()

        if self.devops_agent is not None:
            self.devops_agent.stop()
        if self._devops_task is not None:
            self._devops_task.cancel()
            try:
                await self._devops_task
            except asyncio.CancelledError:
                pass
            self._devops_task = None

        if self._runner_task is not None:
            self._runner_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._runner_task
            self._runner_task = None
        if self._session_task is not None:
            self._session_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._session_task
            self._session_task = None

        for future in self._init_futures.values():
            future.cancel()
        self._init_futures.clear()

        for orchestrator in self.orchestrators.values():
            await orchestrator.stop()
        self.orchestrators.clear()
        if self.sessions is not None:
            await self.sessions.close()
        if self.usage_tracker.unsaved_count:  # usage a failed write kept: one more try (plan D20)
            await self.usage_tracker.aflush()
        if self._checkpointer_stack is not None:  # after the workers: no graph uses it any more
            await self._checkpointer_stack.aclose()
            self._checkpointer_stack = None
        if self._db_engine is not None:
            await self._db_engine.dispose()
            self._db_engine = None
        if self._sync_engine is not None:
            self._sync_engine.dispose()
            self._sync_engine = None
        logger.info("Factory runtime shut down.")

    # -- execution station: runner and settings (execution-station plan E1, E5) ----------------------

    @staticmethod
    def _make_runner() -> Runner | None:
        try:
            return build_runner()
        except RunnerError as exc:  # e.g. RUNNER_MODE=remote without RUNNER_URL: the station stays unusable
            logger.warning("The runner is not usable: %s", exc)
            return None

    def runner_status(self) -> dict:
        """``{"mode": "off" | "fake" | "remote", "ok": bool}`` for ``/api/health`` and the snapshot."""

        mode = self._runner_mode
        if mode == "fake":
            return {"mode": mode, "ok": True}
        if mode == "remote":
            return {"mode": mode, "ok": bool(self._runner_ok) and self.runner is not None}
        return {"mode": "off", "ok": False}

    def _probe_runner(self) -> bool:
        try:
            return bool(self.runner.health().get("docker"))
        except Exception:  # noqa: BLE001 - any failure means "not usable right now"
            return False

    async def _start_runner_monitor(self) -> None:
        """Remote runner: check ``/health`` now and every 10 s, so reading ``runner.ok`` never blocks."""

        if self._runner_mode != "remote" or self.runner is None or not hasattr(self.runner, "health"):
            return
        self._runner_ok = await asyncio.to_thread(self._probe_runner)

        async def loop() -> None:
            while True:
                await asyncio.sleep(10)
                self._runner_ok = await asyncio.to_thread(self._probe_runner)

        self._runner_task = asyncio.create_task(loop(), name="runner-monitor")

    # -- session lines (specs/claude-session-lines) ---------------------------------------------------

    def session_status(self) -> dict:
        """Whether a line can run as sessions here, for ``/api/health``: ``{"mode", "ok", "reason"}``."""

        if self.sessions is None or not self._lineup_in_db():
            return {"mode": "off", "ok": False, "reason": "需要 TASK_STORE=db"}
        return self.sessions.status()

    async def _watch_sessions(self, service: SessionService) -> None:
        """What is left of old sessions goes at once and then every ``SWEEP_EVERY_S``; the state every 10 s."""

        async def in_use() -> set[str]:
            found: set[str] = set()
            for project_id, lines in list(self.orchestrators.items()):
                found |= lines.sessions_at_work | {r.id for r in await service.repo.list_open(project_id)}
            return found

        n = 0
        while True:
            try:
                await service.probe()
                if n % (SWEEP_EVERY_S // 10) == 0:
                    await service.sweep(in_use, self.usage_tracker, self.run_repo)
            except Exception as e:  # noqa: BLE001 - tried again
                logger.warning("Looking after the sessions failed: %s", e)
            n += 1
            await asyncio.sleep(10)

    def _session_orchestrator(self, project_id: str, pipeline_id: str, settings: dict | None) -> SessionOrchestrator:
        service, path = self.sessions, self.project_path(project_id)

        def model() -> str:
            llm = self.project_llm(project_id)
            return llm["model"] if isinstance(llm, dict) and llm.get("provider") == "anthropic" else MOCK_MODEL

        async def run_id(task_id: str) -> int | None:
            run = await self.run_repo.find_open_run(project_id, task_id) if self.run_repo is not None else None
            return None if run is None else run.id

        async def own_agents() -> dict[str, dict]:
            leaving = self._leaving.get(project_id, set())
            return roles(r for r in self._rosters.get(project_id, []) if r.id not in leaving)

        return SessionOrchestrator(
            project_id, path, pipeline_id=pipeline_id, settings=settings, sessions=service.repo,
            space=lambda task, record: service.space(task, record, path, self.execution_settings(project_id), self.runner),
            changes=service.changes, notes=self.notes, default_model=model, roles=own_agents, run_id=run_id, usage_tracker=self.usage_tracker,
            on_event=self._make_event_forwarder(project_id, pipeline_id), task_repo=self.task_repo,
            on_live_event=self._make_live_forwarder(project_id, pipeline_id))

    def _session_line_problem(self, project_id: str) -> str | None:
        """Why the project can not have a session line now."""

        if any(r.id == LEAD_ID for r in self._rosters.get(project_id, [])):
            return f"這個專案已經有 id 是「{LEAD_ID}」的 agent，請先刪除或換一個 id"
        status = self.session_status()
        return None if status["ok"] else f"現在不能使用 session 線：{status['reason']}"

    async def stop_task(self, project_id: str, task_id: str) -> None:
        """``POST /tasks/{id}/stop``: ``ValueError`` when no session is working on the task."""

        await self.wait_ready(project_id)
        if not await self.orchestrators[project_id].stop_task(task_id):
            raise ValueError(f"No session is working on task {task_id}")

    async def approve_session(self, project_id: str, task_id: str, picks: Sequence[Pick] = (),
                              revision: str | None = None) -> None:
        """Write the changes of a session line's task and let it go on: ``ValueError`` when it does not wait
        for the user, :class:`ChangesError` when nothing was written and it still waits."""

        line = self.orchestrators[project_id].session_gate(task_id)
        if line is None or not await line.deliver(task_id, picks, revision):
            raise ValueError("這張任務已經不在等你決定了")

    async def reject_session(self, project_id: str, task_id: str, note: str, budget_usd: float | None) -> None:
        line = self.orchestrators[project_id].session_gate(task_id)
        if line is None:
            raise ValueError("這張任務已經不在等你決定了")
        record = await self.sessions.repo.latest(project_id, task_id)
        if budget_usd is not None and not record.budget_usd <= budget_usd <= BUDGET_MAX:
            raise ChangesError(f"費用上限只能提高，範圍是 {record.budget_usd:g} 到 {BUDGET_MAX:g} 美元")
        if not line.reject(task_id, note, budget_usd):
            raise ValueError("這張任務已經不在等你決定了")

    async def session_changes(self, project_id: str, task_id: str, path: str | None = None) -> dict | None:
        """What the task's newest session changed, for the user; ``path``: one file in full. ``None``: no session
        (or no such file)."""

        record = await self.sessions.repo.latest(project_id, task_id) if self.sessions is not None else None
        if record is None:
            return None
        summary = record.changes or {"state": None, "files": [], "skipped": {}}

        def read() -> list[dict] | None:
            kept = self.sessions.changes.proposal(project_id, record.id)
            if kept is None:
                return None
            return [show(c, None if path else DIFF_LINES) for c in kept[0] if path in (None, c.path)]

        def beside() -> list[str]:
            try:
                return self.sessions.changes.beside(project_id, record.id, self.project_path(project_id))
            except OSError:
                logger.exception("project %s: could not look for old files kept beside their place", project_id)
                return []

        def commands() -> dict[str, list[dict]]:
            try:
                return self.sessions.changes.commands(project_id, record.id)
            except (OSError, ValueError):
                logger.exception("session %s: its commands can not be read", record.id)
                return {}

        files = await asyncio.to_thread(read)
        if path is not None and not files:
            return None
        ran = await asyncio.to_thread(commands)
        return {
            "session_id": record.id, "status": record.status, "error": record.error, "state": summary["state"],
            "revision": summary.get("revision"),  # to send along with the approval
            "kept": files is not None,  # else only the list is left
            "files": files if files is not None else summary["files"], "skipped": summary["skipped"],
            # Old files that could not go back to their place when a write was undone, also after a restart.
            "beside": await asyncio.to_thread(beside),
            "tests_passed": record.tests_passed, "cost_usd": record.cost_usd, "budget_usd": record.budget_usd,
            "agents": [{
                "id": a.id, "name": a.name, "role": a.role, "model": a.model, "status": a.status, "summary": a.summary,
                "input_tokens": a.input_tokens, "output_tokens": a.output_tokens, "cost_usd": a.cost_usd,
                "commands": ran.get(a.id, []),
            } for a in sorted(await self.sessions.repo.list_agents(record.id), key=lambda a: (a.id != LEAD_ID, a.started_at))],
        }

    async def undo_changes(self, project_id: str, task_id: str) -> list[dict]:
        """Returns the notes that came with this task: they stay. ``ValueError``: nothing of this task is in the project; :class:`ChangesError`: it stays as it is."""

        record = await self.sessions.repo.latest(project_id, task_id) if self.sessions is not None else None
        if record is None or record.status not in SESSION_OVER or (record.changes or {}).get("state") != "applied":
            raise ValueError("這張任務沒有可以復原的修改，可能已經在別的地方復原了")
        await asyncio.to_thread(self.sessions.changes.undo, project_id, record.id, self.project_path(project_id))
        await self.sessions.repo.update(record.id, changes={**record.changes, "state": "undone"})
        return await self.notes.of_task(project_id, task_id) if self.notes is not None else []

    def execution_settings(self, project_id: str) -> ExecutionSettings:
        """The project's execution settings (disabled defaults when it has none)."""

        return self._executions.get(project_id) or parse_execution_settings(None)

    def run_agent_settings(self, project_id: str, record: AgentRecord) -> ExecutionSettings:
        """The settings a run agent executes with (live-action-hud plan 10.2a E-c).

        Its own (``agents.execution``) when it has them, else the project's; the project's
        ``enabled`` is the master switch either way. Stored settings that no longer validate (an
        image taken off the allowlist, say) fall back to the project's with a warning.
        """

        project = self.execution_settings(project_id)
        if record.execution is None:
            return project
        try:
            own = parse_execution_settings(record.execution)
        except ExecutionSettingsError as exc:
            logger.warning("Run agent %s of project %s: its own execution settings are invalid (%s); "
                           "using the project's", record.id, project_id, exc)
            return project
        return own.model_copy(update={"enabled": project.enabled})

    def _run_record(self, project_id: str, agent_id: str) -> AgentRecord:
        record = next((r for r in self._rosters.get(project_id, []) if r.id == agent_id), None)
        if record is None:
            raise LineupRequestError(404, f"找不到 agent：{agent_id}")
        if record.kind != "run":
            raise LineupRequestError(422, f"「{record.display_name}」不是執行站（run），沒有執行設定",
                                     [{"field": "agent_id", "message": "只有 kind=run 的 agent 有執行設定"}])
        return record

    def agent_execution_view(self, project_id: str, agent_id: str) -> dict:
        """``GET /agents/{id}/execution``: own settings (or ``None``) and what it really runs with."""

        record = self._run_record(project_id, agent_id)
        own = None
        if record.execution is not None:
            own = {k: v for k, v in record.execution.items() if k != "enabled"}
        effective = self.run_agent_settings(project_id, record).model_dump()
        return {"agent_id": agent_id, "follows_default": record.execution is None, "settings": own,
                "effective_settings": effective}

    async def agent_execution(self, project_id: str, agent_id: str) -> dict:
        await self._ready_for_reads(project_id)
        return self.agent_execution_view(project_id, agent_id)

    async def update_agent_execution(self, project_id: str, agent_id: str, payload) -> tuple[dict, str]:
        """``PUT /agents/{id}/execution``: a run agent's own settings, or ``null`` to follow the
        project's again. Validated like the project's (image allowlist, a required command); the
        project switch stays the master. Applies like any lineup change (now / next task)."""

        orchestrator = await self._writable(project_id)
        if payload is not None and not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件，或 null（回到跟專案預設）")
        stored = None
        if payload is not None:
            try:
                settings = exec_templates.validate_project_execution({**payload, "enabled": True})
            except ExecutionSettingsError as exc:
                raise LineupRequestError(422, "執行設定的內容不合格", exc.errors) from None
            stored = {k: v for k, v in settings.model_dump().items() if k != "enabled"}
        async with self._lock_for(project_id):
            record = self._run_record(project_id, agent_id)
            before = record.execution
            await self.lineup_repo.update_agent(project_id, agent_id, execution=stored)
            try:
                await self._refresh_roster(project_id)
                effective = await self._request_every_line(project_id, orchestrator)
            except BaseException:
                await self.lineup_repo.update_agent(project_id, agent_id, execution=before)
                await self._refresh_roster(project_id)
                raise
        return self.agent_execution_view(project_id, agent_id), effective

    async def _load_execution(self, project_id: str) -> None:
        settings = await self.project_repo.get_settings(project_id) if self.project_repo is not None else None
        try:
            self._executions[project_id] = parse_execution_settings((settings or {}).get("execution"))
        except ExecutionSettingsError as exc:
            logger.warning("Project %s: stored execution settings are invalid (%s); execution stays off",
                           project_id, exc)
            self._executions[project_id] = parse_execution_settings(None)

    async def execution_overview(self, project_id: str) -> dict:
        """``GET /execution``: the settings, the runner status and the images a project may choose."""

        await self._ready_for_reads(project_id)
        return {
            "settings": self.execution_settings(project_id).model_dump(),
            "runner": self.runner_status(),
            "images": exec_templates.image_allowlist(),
            "run_seats": [r.id for r in self._rosters.get(project_id, []) if r.kind == "run"],
            # Each run agent and whether it follows these settings or has its own (plan 10.2a E-c4).
            "run_agents": [
                {"id": r.id, "display_name": r.display_name, "follows_default": r.execution is None}
                for r in self._rosters.get(project_id, []) if r.kind == "run"
            ],
        }

    async def update_execution(self, project_id: str, payload) -> tuple[dict, str]:
        """``PUT /execution``: replace the project's execution settings; agents are rebuilt and the
        change follows ``request_lineup`` (now when idle, else with the next task)."""

        orchestrator = await self._writable(project_id)
        if self.project_repo is None:
            raise LineupRequestError(409, "沒有專案資料表，無法儲存設定")
        try:
            settings = exec_templates.validate_project_execution(payload)
        except ExecutionSettingsError as exc:
            raise LineupRequestError(422, "執行設定的內容不合格", exc.errors) from None
        if settings.enabled and self.runner_status()["mode"] == "off":
            raise LineupRequestError(409, "runner 沒有啟用（RUNNER_MODE=off），無法啟用執行站；請用 compose.runner.yml 啟動")
        async with self._lock_for(project_id):
            run_seats = [r for r in self._rosters[project_id] if r.kind == "run"]
            if not settings.enabled and run_seats:
                names = "、".join(f"「{r.display_name}」" for r in run_seats)
                raise LineupRequestError(409, f"編制裡還有執行座位{names}，請先把它刪除再停用執行站")
            before = self.execution_settings(project_id)
            await self.project_repo.set_execution(project_id, settings.model_dump())
            try:
                self._executions[project_id] = settings
                await self._refresh_roster(project_id)
                effective = await self._request_every_line(project_id, orchestrator)
            except BaseException:
                self._executions[project_id] = before
                await self.project_repo.set_execution(project_id, before.model_dump())
                await self._refresh_roster(project_id)
                raise
        return (await self.execution_overview(project_id)), effective

    # -- project bootstrap -------------------------------------------------------

    def project_path(self, project_id: str) -> Path:
        return self.projects_dir / project_id

    def project_exists(self, project_id: str) -> bool:
        path = self.project_path(project_id)
        return path.is_dir() and not project_id.startswith(".")

    def ensure_project(self, project_id: str) -> PipelineOrchestrator | None:
        """Bootstrap (or return the existing) orchestrator for a project.

        Returns ``None`` when no such folder exists. Safe to call repeatedly;
        API/WS handlers use it so projects added after startup work lazily.
        """

        if project_id in self.orchestrators:
            return self.orchestrators[project_id]
        if not self.project_exists(project_id):
            return None

        path = self.project_path(project_id)
        if not detect_structure(path).has_agents_dir:
            create_default_agents(path)  # Requirement 2.2
            logger.info("Created default agent configs for project %s", project_id)

        configs = load_agent_configs(path)

        def line_orchestrator(pipeline_id: str) -> PipelineOrchestrator:
            # One orchestrator per line (plan 10.2), with its own agents; its events are forwarded
            # naming its line.
            agents = self._build_pipeline_agents(configs)
            return PipelineOrchestrator(
                project_id=project_id,
                project_path=path,
                pm_agent=agents["PM_agent"],
                swe_agent=agents["SWE_agent"],
                qa_agent=agents["QA_agent"],
                on_event=self._make_event_forwarder(project_id, pipeline_id),
                usage_tracker=self.usage_tracker,
                task_repo=self.task_repo if self.task_store == "db" else None,
                lineup_repo=self.lineup_repo if self._lineup_in_db() else None,
                on_live_event=self._make_live_forwarder(project_id, pipeline_id),
                lineup=replace(DEFAULT_LINEUP, pipeline_id=pipeline_id),
                stream_tokens=config.is_live_tokens(),
            )

        orchestrator = ProjectPipelines(project_id, line_orchestrator, default_pipeline_id=DEFAULT_PIPELINE_ID)
        orchestrator.session_factory = lambda pid, settings: self._session_orchestrator(project_id, pid, settings)
        orchestrator.agents_for = lambda pid, given: self._agents_for_line(project_id, pid, given)
        self.orchestrators[project_id] = orchestrator
        if self._lineup_in_db():
            orchestrator.on_lineup_applied = self._lineup_applied_hook(project_id)

        if self.task_store == "db":
            # The watcher is created here but only started by _init_db_project, after the
            # startup steps of plan D3 (1) have run for this project.
            self.watchers[project_id] = TaskWatcher(
                orchestrator.enqueue,
                watch_dir=path,
                on_file_changed=self._file_changed_handler(project_id),
            )
            self._schedule_init(project_id)
            return orchestrator

        watcher = TaskWatcher(orchestrator.enqueue, watch_dir=path)
        watcher.start()
        self.watchers[project_id] = watcher

        try:
            loop_running = asyncio.get_running_loop().is_running()
        except RuntimeError:
            loop_running = False
        if loop_running:
            orchestrator.start()
            # Pick up pending tasks that already exist on disk.
            dispatched = watcher.scan_now()
            if dispatched:
                logger.info(
                    "Enqueued %d existing pending task(s) for project %s",
                    len(dispatched),
                    project_id,
                )
        return orchestrator

    def _build_pipeline_agents(self, configs: list[AgentConfig]) -> dict:
        """Instantiate PM/SWE/QA agents from configs, defaulting missing ones."""

        by_name = {c.name: c for c in configs}
        agents = {}
        for name, cls in _PIPELINE_AGENT_CLASSES.items():
            agent_config = by_name.get(name) or DEFAULT_AGENT_CONFIGS[name]
            agents[name] = cls(agent_config, projects_dir=self.projects_dir)
        return agents

    # -- DB mode: startup order, importing, recovery (plan D3 (1), D24) -------------------

    async def _open_database(self) -> None:
        """Build the repositories from ``DATABASE_URL`` unless they were injected."""

        if self.task_repo is not None:
            return
        from core.stores.pg import (
            PgImportRepository,
            PgLineupRepository,
            PgNoteRepository,
            PgProjectRepository,
            PgProposalRepository,
            PgRunRepository,
            PgSessionRepository,
            PgTaskRepository,
            PgUsageRepository,
        )
        from core.stores.usage_store import PgUsageStore
        from db.session import create_engine_for, create_sync_engine_for, session_factory

        self._db_engine = create_engine_for(config.get_database_url())
        sessions = session_factory(self._db_engine)
        self.task_repo = PgTaskRepository(sessions)
        if self.run_repo is None:
            self.run_repo = PgRunRepository(sessions)
        if self.project_repo is None:
            self.project_repo = PgProjectRepository(sessions)
        if self.usage_repo is None:
            self.usage_repo = PgUsageRepository(sessions)
        if self.lineup_repo is None:
            self.lineup_repo = PgLineupRepository(sessions)
        if self.import_repo is None:
            self.import_repo = PgImportRepository(sessions)
        if self.proposal_repo is None:
            self.proposal_repo = PgProposalRepository(sessions)
        if self.notes is None:
            self.notes = NoteBook(PgNoteRepository(sessions))
        if self.sessions is None:
            self.sessions = SessionService(PgSessionRepository(sessions), self._session_data)
        if self._usage_store is None:
            # Creating an engine does not connect; the first query does (in _ensure_usage_loaded).
            self._sync_engine = create_sync_engine_for(config.get_database_url())
            self._usage_store = PgUsageStore(self._sync_engine)
        logger.info("Database connected (%s)", config.mask_database_url(config.get_database_url()))

    async def _attach_checkpointer(self, orchestrator: PipelineOrchestrator) -> None:
        """Give a DB-mode graph the shared checkpointer, opening it first if need be (plan D7).

        ``PIPELINE_CHECKPOINTER=postgres``: the ``AsyncPostgresSaver`` is opened (and its tables
        set up) once, before the first project's worker starts, and closed by :meth:`shutdown`.
        Lazy like the usage load, so a runtime with no project never touches the database. If
        opening fails it raises: the project stays idle like any other init failure.
        """

        if orchestrator.engine != "langgraph":
            return  # legacy has no graph (and legacy + postgres never starts, plan D23)
        if self.checkpointer is None and config.get_pipeline_checkpointer() == "postgres":
            async with self._checkpointer_lock:
                if self.checkpointer is None:
                    # Imported here: only this mode needs it (legacy never loads langgraph, AC23).
                    from core.checkpointing import open_postgres_checkpointer

                    stack = contextlib.AsyncExitStack()
                    self.checkpointer = await stack.enter_async_context(
                        open_postgres_checkpointer(config.get_database_url())
                    )
                    self._checkpointer_stack = stack
                    logger.info("LangGraph checkpointer: PostgreSQL (tables ready)")
        if self.checkpointer is not None:
            orchestrator.use_checkpointer(self.checkpointer)

    async def _ensure_usage_loaded(self) -> None:
        """Make usage durable (AC6): load past records once, then write every new one through.

        Runs before the first project's worker starts, so the totals and the budget pause are
        those from before the restart by the time any task can spend. Lazy (not in startup) so a
        runtime with no project never touches the database. If it fails, it raises: the calling
        project stays idle like any other init failure, and the next project init retries.
        """

        if self._usage_store is None or self._usage_loaded:
            return
        async with self._usage_lock:
            if self._usage_loaded:
                return
            # The store is synchronous: read it off the event loop. No worker is running yet,
            # so nothing records while the totals are rebuilt.
            loaded = await asyncio.to_thread(self.usage_tracker.attach_store, self._usage_store)
            self._usage_loaded = True
            logger.info("Loaded %d stored usage record(s)", loaded)

    def _schedule_init(self, project_id: str) -> None:
        """Run :meth:`_init_db_project` on the event loop, whichever thread we are on."""

        if self._loop is None:  # no loop yet (before startup): startup schedules it
            self._deferred_init.append(project_id)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        coro = self._init_db_project(project_id)
        if running is self._loop:
            future = asyncio.ensure_future(coro)
        elif self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)  # called from a threadpool
        else:  # pragma: no cover - loop stopped
            coro.close()
            return
        self._init_futures[project_id] = future

    async def _open_imported(self, project_id: str) -> None:
        """Start a project an import has just put in place."""

        await asyncio.to_thread(self.ensure_project, project_id)
        await self.wait_ready(project_id)
        self._raise_if_init_failed(project_id)

    async def wait_ready(self, project_id: str | None = None) -> None:
        """Wait until DB-mode initialisation of one project (or all) has finished."""

        ids = [project_id] if project_id is not None else list(self._init_futures)
        for pid in ids:
            future = self._init_futures.get(pid)
            if future is None:
                continue
            if isinstance(future, asyncio.Future):
                await future
            else:
                await asyncio.wrap_future(future)

    def _lock_for(self, project_id: str) -> _ProjectLock:
        return self._project_locks.setdefault(project_id, _ProjectLock())

    async def _init_db_project(self, project_id: str) -> None:
        """The startup order of plan D3 (1), for one project.

        0. a project the database has never seen is migrated first (plan D3 (3)),
        1. import every task file *without* enqueueing,
        2. deal with tasks the previous run left in flight,
        3. enqueue the pending tasks from the database, once, most urgent first,
        4. start the worker and the watcher (it only reacts to later changes).
        """

        orchestrator = self.orchestrators[project_id]
        watcher = self.watchers[project_id]
        async with self._lock_for(project_id):
            try:
                await self._init_db_project_locked(project_id, orchestrator, watcher)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Nothing was half-applied (a migration rolls back); the project simply stays
                # idle until the next start retries. Other projects are unaffected.
                logger.exception("Could not initialise project %s in the database; it stays idle", project_id)
                self._init_failed.add(project_id)

    async def _init_db_project_locked(self, project_id, orchestrator, watcher) -> None:
        await self._ensure_usage_loaded()
        await self._attach_checkpointer(orchestrator)
        if self.project_repo is not None:
            # First: the project row. The lineup import below appends its notes to it.
            await migrate_project(project_id, self.project_path(project_id), self.project_repo)
        pending_seats = None
        if self._lineup_in_db():
            pending_seats = await self._load_lineup(project_id, orchestrator)
        importer = TaskImporter(self.task_repo, project_id)
        for path in await asyncio.to_thread(watcher.existing_task_files):
            await importer.import_file(path)
        if self.sessions is not None:
            await self.sessions.recover(project_id, self.project_path(project_id))
        await self._recover_in_flight(project_id)
        if self.sessions is not None:
            await self.sessions.close_lost(project_id, orchestrator.sessions_taken_up)
        if self.run_repo is not None:
            lines: dict[str, str] = {}
            for run in await self.run_repo.list_project_runs(project_id):  # newest run first per task
                lines.setdefault(run.task_id, run.pipeline_id or DEFAULT_PIPELINE_ID)
            self._task_lines[project_id] = lines
        # Also starts the done / failed counters from the database (before the worker starts).
        await self._refresh_task_cache(project_id)
        for pipeline_id, seat_ids in (pending_seats or {}).items():
            # After the gates are restored: a resumed task keeps the line busy until it is done,
            # so request_lineup defers the change to the next task (plan D17, 2026-11-23).
            await self._apply_stored_pending(project_id, orchestrator, seat_ids, pipeline_id)
        if self._lineup_in_db():
            await self._settle_leaving(project_id, orchestrator)
        pending = await self.task_repo.list_pending(project_id)
        self._enqueue_found(project_id, orchestrator, pending)
        orchestrator.start()
        await asyncio.to_thread(watcher.prime)
        watcher.start()
        await self._refresh_task_cache(project_id)

    # -- DB mode: the lineup (plan D4, D17) ---------------------------------------------------------

    def _lineup_in_db(self) -> bool:
        return self.task_store == "db" and self.lineup_repo is not None

    async def _load_lineup(self, project_id: str, orchestrator: PipelineOrchestrator):
        """Roster and seats from the database (imported from ``agents/*.yaml`` the first time).

        The orchestrator starts on the stored seats, which are the ones a task restored at its
        gate was running on; the seats still waiting for a task (``pending_seats``) are returned
        for :meth:`_apply_stored_pending`, which runs after the gates are restored.
        """

        await import_from_agent_files(project_id, self.project_path(project_id), self.lineup_repo)
        if self.project_repo is not None:
            await import_execution_file(project_id, self.project_path(project_id), self.project_repo)
        await self._load_execution(project_id)
        await self.reload_project_llm(project_id, rebuild=False)
        await self._refresh_roster(project_id)
        ids = {r.id for r in self._rosters[project_id] if not r.builtin}
        self._leaving[project_id] = set(await self.lineup_repo.list_leaving(project_id)) & ids
        records = await self.lineup_repo.list_pipelines(project_id)  # the default first
        if not records or not records[0].is_default:
            # The import always writes it; a database edited by hand may not have it.
            record = PipelineRecord(DEFAULT_PIPELINE_ID, DEFAULT_PIPELINE_NAME, True, DEFAULT_LINEUP.ids)
            await self.lineup_repo.save_pipeline(project_id, record)
            records = [record, *[r for r in records if r.id != DEFAULT_PIPELINE_ID]]
        lineups: list[Lineup] = []
        sessions = {r.id: r.session for r in records if r.mode == "session"} if self.sessions is not None else {}
        for record in records:
            if record.id in sessions:
                lineups.append(session_lineup(record.id, session_settings(record.session)))
                continue
            try:
                lineup = self._lineup_of(project_id, record.seats, record.id, leaving_ok=True)
                if errors := lineup_errors(lineup):
                    raise InvalidLineup(errors)
            except ValueError as exc:
                if not record.is_default:
                    logger.warning("Project %s: line %s with the seats %s can not run (%s); leaving it out",
                                   project_id, record.id, list(record.seats), exc)
                    continue
                logger.warning("Project %s: the stored seats %s can not run (%s); using %s",
                               project_id, list(record.seats), exc, list(DEFAULT_LINEUP.ids))
                lineup = replace(DEFAULT_LINEUP, pipeline_id=record.id)
            lineups.append(lineup)
        kept = {lineup.pipeline_id for lineup in lineups}
        self._pipeline_names[project_id] = {r.id: r.name for r in records if r.id in kept}
        orchestrator.adopt_lines(lineups, self._agent_instances[project_id],
                                 routes={r.id: r.route for r in records}, sessions=sessions)
        return {r.id: r.pending_seats for r in records if r.id in kept and r.pending_seats is not None}

    async def _apply_stored_pending(self, project_id: str, orchestrator, seat_ids,
                                    pipeline_id: str = DEFAULT_PIPELINE_ID) -> None:
        """Hand the seats the previous process left pending to ``request_lineup``."""

        try:
            lineup = self._lineup_of(project_id, seat_ids, pipeline_id)
            effective = await orchestrator.request_lineup(
                lineup, self._agent_instances[project_id], roster=self.roster_views(project_id)
            )
        except ValueError as exc:
            logger.warning("Project %s: dropping the pending seats %s, they can not run (%s)",
                           project_id, list(seat_ids), exc)
            await self.lineup_repo.set_pending_seats(project_id, pipeline_id, None)
            return
        logger.info("Project %s: pending seats %s applied %s", project_id, list(seat_ids),
                    "now" if effective == "now" else "with the next task")

    async def _settle_leaving(self, project_id: str, orchestrator) -> None:
        """Startup: finish the removals the previous process left (after the gates are restored).

        A leaving agent still seated with no change pending (the process stopped between the
        two writes of ``delete_agent``) gets its seat-removal asked again; one on no seat at all
        goes now. If the seats can not run without it, it simply stays as a normal agent.
        """

        leaving = self._leaving.get(project_id, set())
        for lineup in orchestrator.lines:
            pid = lineup.pipeline_id
            if not leaving or orchestrator.pending_lineup_of(pid) is not None or not leaving & set(lineup.ids):
                continue
            seats = [s for s in lineup.ids if s not in leaving]
            try:
                await self._request_lineup(project_id, orchestrator, seats, pid)
            except ValueError as exc:
                logger.warning("Project %s: agents %s can not leave the seats of line %s (%s); keeping them",
                               project_id, sorted(leaving), pid, exc)
                leaving.clear()
                await self.lineup_repo.set_leaving(project_id, [])
        await self._finish_leaving(project_id)

    def _lineup_applied_hook(self, project_id: str):
        async def hook(_lineup: Lineup) -> list[dict] | None:
            # From the worker at a task's end this waits for a running API write; inside an API
            # write (the change applied at once) that write already holds the lock.
            async with self._lock_for(project_id):
                return await self._finish_leaving(project_id)

        return hook

    async def _finish_leaving(self, project_id: str) -> list[dict] | None:
        """Delete the leaving agents no lineup needs any more (neither the running nor the
        pending one). Returns the roster after that, or ``None`` when nothing went.

        Called with the project lock held, so no API write changes the roster in between.
        """

        leaving = self._leaving.get(project_id)
        orchestrator = self.orchestrators.get(project_id)
        if not leaving or orchestrator is None:
            return None
        needed: set[str] = set()
        for lineup in orchestrator.lines:  # every line, running and pending seats
            pending = orchestrator.pending_lineup_of(lineup.pipeline_id)
            needed |= set(lineup.ids) | set(() if pending is None else pending.ids)
        gone = sorted(leaving - needed)
        if not gone:
            return None
        # In memory first (no await in between), so a request in between sees a whole roster.
        leaving.difference_update(gone)
        self._rosters[project_id] = [r for r in self._rosters[project_id] if r.id not in gone]
        for agent_id in gone:
            self._agent_instances[project_id].pop(agent_id, None)
            for line in self._line_agents.get(project_id, {}).values():
                line.pop(agent_id, None)
            self._effective.get(project_id, {}).pop(agent_id, None)
        for agent_id in gone:
            await self.lineup_repo.delete_agent(project_id, agent_id)
        await self.lineup_repo.set_leaving(project_id, sorted(leaving))
        logger.info("Project %s: agents %s left and were deleted", project_id, gone)
        return self.roster_views(project_id)

    async def _refresh_roster(self, project_id: str) -> None:
        """Re-read the roster and (re)build every agent instance (file I/O in a thread)."""

        records = await self.lineup_repo.list_agents(project_id)
        orchestrator = self.orchestrators.get(project_id)
        others = [l.pipeline_id for l in orchestrator.lines[1:]] if orchestrator is not None else []

        def build():
            agents, effective = self._build_roster_agents(project_id, records)
            return agents, effective, {pid: self._build_roster_agents(project_id, records)[0] for pid in others}

        agents, effective, lines = await asyncio.to_thread(build)
        self._rosters[project_id] = records
        self._agent_instances[project_id] = agents
        self._line_agents[project_id] = lines
        self._effective[project_id] = effective

    def _agents_for_line(self, project_id: str, pipeline_id: str, given):
        """The instances line ``pipeline_id`` runs on: the default line takes the roster's
        (``_agent_instances``), another line its own copies built from the same roster."""

        orchestrator = self.orchestrators.get(project_id)
        default = orchestrator.default_pipeline_id if orchestrator is not None else DEFAULT_PIPELINE_ID
        if pipeline_id == default or project_id not in self._rosters or given is not self._agent_instances.get(project_id):
            # Only the roster's instances are swapped (a caller handing its own agents keeps them).
            return given
        lines = self._line_agents.setdefault(project_id, {})
        if pipeline_id not in lines:
            lines[pipeline_id], _ = self._build_roster_agents(project_id, self._rosters[project_id])
        return lines[pipeline_id]

    def _resolve(self, project_id: str, agent_llm):
        return resolve_llm(agent_llm, self._project_llms.get(project_id, "mock"),
                           force_mock=config.is_force_mock(), env=os.environ)

    def _build_roster_agents(self, project_id: str, records: list[AgentRecord]):
        """One agent per roster entry, on the LLM :func:`resolve_llm` picks (plan D21): built-ins
        from their YAML config with the stored prompt, custom seats as :class:`CustomAgent`.
        Returns ``(agents, effective_llm)`` by agent id."""

        configs = {c.name: c for c in load_agent_configs(self.project_path(project_id))}
        agents: dict[str, BaseAgent] = {}
        effective: dict[str, dict] = {}
        for record in records:
            if record.kind == "run":
                # No LLM: the station runs the project's commands in a sandbox (plan E1, E9).
                settings = self.run_agent_settings(project_id, record)
                agents[record.id] = RunAgent(record.id, settings, self.runner, projects_dir=self.projects_dir)
                effective[record.id] = sandbox_effective_llm(settings.image)
                continue
            resolved = self._resolve(project_id, record.llm)
            effective[record.id] = resolved.to_dict()
            if record.builtin:
                name = _BUILTIN_CONFIG[record.id]
                base = configs.get(name) or DEFAULT_AGENT_CONFIGS[name]
                agent_config = base.model_copy(update={
                    "system_prompt": record.system_prompt, "max_retries": record.max_retries,
                    **resolved.agent_config_fields(),
                })
                agents[record.id] = _PIPELINE_AGENT_CLASSES[name](agent_config, projects_dir=self.projects_dir)
                continue
            agent_config = custom_agent_config(
                self._seat_of(record), record.system_prompt,
                llm_provider=resolved.provider, llm_model=resolved.model, max_retries=record.max_retries,
            )
            agents[record.id] = CustomAgent(self._seat_of(record), agent_config, projects_dir=self.projects_dir)
        return agents, effective

    # -- the project's LLM (plan D21) ----------------------------------------------------------------

    async def reload_project_llm(self, project_id: str, *, rebuild: bool = True) -> None:
        """Read ``projects.settings.llm`` again (``"mock"`` when unset or without a project row)."""

        settings = await self.project_repo.get_settings(project_id) if self.project_repo is not None else None
        self._project_llms[project_id] = (settings or {}).get("llm", "mock")
        if rebuild and project_id in self._rosters:
            await self._refresh_roster(project_id)

    def project_llm(self, project_id: str):
        return self._project_llms.get(project_id, "mock")

    def settings_view(self, project_id: str) -> dict:
        """``GET /settings`` and snapshot ``llm`` (minus the key name): never the key itself."""

        return {
            "llm": self.project_llm(project_id),
            "force_mock": config.is_force_mock(),
            "anthropic_key_present": key_present("anthropic", os.environ),
            "models": model_options(),
        }

    def project_llm_client(self, project_id: str, *, mock_role_key: str | None = None) -> LLMClient:
        """A client on the project's default LLM (for project-level work such as staffing, phase 3)."""

        resolved = self._resolve(project_id, None)
        agent_config = AgentConfig(
            name=f"{project_id}-project", role="project", description="project-level LLM",
            system_prompt="", **resolved.agent_config_fields(),
        )
        return get_llm_client(agent_config, mock_role_key=mock_role_key)

    async def _publish_llm_updated(self, project_id: str, effective: str) -> None:
        await self.event_bus.publish(project_id, EVENT_LLM_UPDATED, {
            "project_llm": self.project_llm(project_id),
            "agents": self.roster_views(project_id),
            "effective": effective,
        })

    async def settings_overview(self, project_id: str) -> dict:
        await self._ready_for_reads(project_id)
        return self.settings_view(project_id)

    async def update_settings(self, project_id: str, payload) -> tuple[dict, str]:
        """``PUT /settings``: the project's default LLM; agents are rebuilt and the change follows
        ``request_lineup`` (now when idle, else with the next task), then ``llm:updated``."""

        orchestrator = await self._writable(project_id)
        if self.project_repo is None:
            raise LineupRequestError(409, "沒有專案資料表，無法儲存設定")
        if not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件")
        errors = _field_errors(payload, _SETTINGS_FIELDS)
        if "llm" not in payload:
            errors.append({"field": "llm", "message": "缺少 llm"})
        else:
            errors += validate_llm_choice(payload["llm"], allow_null=False)
        if errors:
            raise LineupRequestError(422, "設定的內容不合格", errors)
        async with self._lock_for(project_id):
            before = self.project_llm(project_id)
            await self.project_repo.set_llm(project_id, payload["llm"])
            try:
                await self.reload_project_llm(project_id)
                effective = await self._request_every_line(project_id, orchestrator)
            except BaseException:
                await self.project_repo.set_llm(project_id, before)
                await self.reload_project_llm(project_id)
                raise
            await self._publish_llm_updated(project_id, effective)
            return self.settings_view(project_id), effective

    @staticmethod
    def _seat_of(record: AgentRecord) -> Seat:
        if record.builtin:
            return _BUILTIN_SEAT[record.id]
        return Seat(record.id, record.kind, False, record.display_name, record.duty, record.look)

    def _leaving_errors(self, project_id: str, seat_ids) -> list[dict]:
        leaving = [s for s in seat_ids if s in self._leaving.get(project_id, ())]
        if not leaving:
            return []
        return [{"field": "seats", "message": f"已經刪除、這張任務做完就離開：{'、'.join(leaving)}"}]

    def _lineup_of(self, project_id: str, seat_ids, pipeline_id: str = DEFAULT_PIPELINE_ID, *,
                   leaving_ok: bool = False) -> Lineup:
        """The ``Lineup`` of stored seat ids; raises ``InvalidLineup`` for an id not in the roster
        (or of an agent leaving with the running task, unless ``leaving_ok``)."""

        by_id = {record.id: record for record in self._rosters.get(project_id, [])}
        unknown = [seat_id for seat_id in seat_ids if seat_id not in by_id]
        if unknown:
            raise InvalidLineup([{"field": "seats", "message": f"沒有這個 agent：{'、'.join(unknown)}"}])
        errors = [] if leaving_ok else self._leaving_errors(project_id, seat_ids)
        if errors:
            raise InvalidLineup(errors)
        return Lineup(pipeline_id, tuple(self._seat_of(by_id[seat_id]) for seat_id in seat_ids))

    async def request_seats(self, project_id: str, pipeline_id: str, seat_ids) -> tuple[dict, str]:
        """Change a pipeline's seats (``PUT /pipelines/{pid}``): ``(PipelineView, effective)``.

        Validated first (``InvalidLineup`` with the errors, nothing changes); then the orchestrator
        applies it now or with the next task and is the only one writing ``pipelines``
        (``seats`` when applied, ``pending_seats`` while deferred). ``KeyError`` for an unknown
        pipeline.
        """

        await self._writable(project_id)
        async with self._lock_for(project_id):
            orchestrator = self.orchestrators[project_id]
            if (not self._has_line(orchestrator, pipeline_id)
                    or await self.lineup_repo.get_pipeline(project_id, pipeline_id) is None):
                raise KeyError(pipeline_id)
            lineup = self._lineup_of(project_id, list(seat_ids), pipeline_id)
            errors = lineup_errors(lineup)
            if errors:
                raise InvalidLineup(errors)
            effective = await orchestrator.request_lineup(
                lineup, self._agent_instances[project_id], roster=self.roster_views(project_id)
            )
        return self._pipeline_view(project_id, pipeline_id), effective

    # -- several lines (plan 10.1; Task 43) ---------------------------------------------------------

    @staticmethod
    def _has_line(orchestrator, pipeline_id) -> bool:
        return any(lineup.pipeline_id == pipeline_id for lineup in orchestrator.lines)

    def _pipeline_view(self, project_id: str, pipeline_id: str) -> dict:
        return next(view for view in self.pipeline_views(project_id) if view["id"] == pipeline_id)

    async def update_pipeline(self, project_id: str, pipeline_id: str, payload) -> tuple[dict, str]:
        """``PUT /pipelines/{pid}``: change a line's ``seats``, ``name`` and/or ``route``.

        Seats follow ``request_lineup`` (now, or with the next task); a name or a rule changes at
        once. ``KeyError`` for an unknown line; ``InvalidLineup`` for seats that can not run;
        ``LineupRequestError`` 422 for anything else not right. Nothing changes on a refusal.
        """

        orchestrator = await self._writable(project_id)
        if not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件")
        async with self._lock_for(project_id):
            stored = await self.lineup_repo.get_pipeline(project_id, pipeline_id)
            if stored is None or not self._has_line(orchestrator, pipeline_id):
                raise KeyError(pipeline_id)
            errors = _field_errors(payload, _PIPELINE_UPDATE_FIELDS)
            errors += _pipeline_field_errors(payload, need_all=False, was=stored.mode)
            if not errors and not set(payload) & _PIPELINE_UPDATE_FIELDS:
                errors.append({"field": "seats", "message": "至少要改 seats、name、route、mode、session 其中一項"})
            if "route" in payload:
                errors += validate_route(payload["route"], is_default=stored.is_default)
            if errors:
                raise LineupRequestError(422, "這條線的內容不合格", errors)
            lineup = None
            if "seats" in payload:
                lineup = self._lineup_of(project_id, payload["seats"], pipeline_id)
                if seat_errors := lineup_errors(lineup):
                    raise InvalidLineup(seat_errors)
            name = payload["name"].strip() if "name" in payload else stored.name
            route = payload["route"] if "route" in payload else stored.route
            effective = "now"
            mode = payload.get("mode", stored.mode)
            if mode != stored.mode:
                session = payload.get("session")
                await self._change_mode(project_id, orchestrator, stored, lineup, replace(
                    stored, name=name, route=route, mode=mode, session=session, pending_seats=None,
                    seats=(LEAD_ID,) if lineup is None else lineup.ids))
                return self._pipeline_view(project_id, pipeline_id), effective
            if "session" in payload and mode == "session":
                stored = replace(stored, session=payload["session"])
                await self.lineup_repo.save_pipeline(project_id, stored)
                orchestrator.session_line(pipeline_id).configure(stored.session)
                if orchestrator.busy_task_id(pipeline_id) is not None:
                    effective = "next_task"
            if "name" in payload or "route" in payload:
                await self.lineup_repo.save_pipeline(project_id, replace(stored, name=name, route=route))
                self._pipeline_names.setdefault(project_id, {})[pipeline_id] = name
                orchestrator.set_route(pipeline_id, route)
            if lineup is not None:
                effective = await orchestrator.request_lineup(
                    lineup, self._agent_instances[project_id], roster=self.roster_views(project_id))
            else:
                await orchestrator.announce_line(pipeline_id, name, self.roster_views(project_id))
        return self._pipeline_view(project_id, pipeline_id), effective

    async def _change_mode(self, project_id: str, orchestrator, old: PipelineRecord, lineup: Lineup | None,
                           new: PipelineRecord) -> None:
        """A line of seats becomes a session line or back; only while it is idle (plan S1)."""

        if new.mode == "session":
            if problem := self._session_line_problem(project_id):
                raise LineupRequestError(409, problem)
            lineup = session_lineup(new.id, session_settings(new.session))
        if busy := orchestrator.busy_task_id(new.id):
            raise LineupRequestError(409, f"任務 {busy} 正在這條線上，做完之後再切換模式")
        await self.lineup_repo.save_pipeline(project_id, new)
        self._pipeline_names.setdefault(project_id, {})[new.id] = new.name
        orchestrator.set_route(new.id, new.route)
        try:
            await orchestrator.replace_line(
                lineup, self._agent_instances[project_id], name=new.name, mode=new.mode, session=new.session,
                roster=self.roster_views(project_id))
        except ValueError:  # a task began while the row was written
            await self.lineup_repo.save_pipeline(project_id, old)
            self._pipeline_names[project_id][new.id] = old.name
            orchestrator.set_route(new.id, old.route)
            raise LineupRequestError(409, "這條線有任務正在開始，做完之後再切換模式") from None
        await self._finish_leaving(project_id)  # an agent leaving that only sat here goes now
        logger.info("Project %s: line %s is now of mode %s", project_id, new.id, new.mode)

    async def add_pipeline(self, project_id: str, payload) -> dict:
        """``POST /pipelines``: a new line (never the default), usable at once: its PipelineView.

        ``{"id"?, "name", "seats", "route"?}``; without ``id`` one is made (``line-2``...).
        ``LineupRequestError`` 422 / 409 (an id taken, already three lines); ``InvalidLineup`` for
        seats that can not run.
        """

        orchestrator = await self._writable(project_id)
        if not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件")
        async with self._lock_for(project_id):
            taken = {lineup.pipeline_id for lineup in orchestrator.lines}
            taken |= {p.id for p in await self.lineup_repo.list_pipelines(project_id)}
            errors = _field_errors(payload, _PIPELINE_CREATE_FIELDS)
            pipeline_id = payload.get("id")
            if pipeline_id is None:
                pipeline_id = next(f"line-{n}" for n in range(2, 100) if f"line-{n}" not in taken)
            elif not isinstance(pipeline_id, str) or not AGENT_ID_RE.match(pipeline_id):
                errors.append({"field": "id", "message": "線的 id 必須是 2–24 個字元，小寫英文字母開頭"})
            errors += _pipeline_field_errors(payload, need_all=True)
            errors += validate_route(payload.get("route"))
            if errors:
                raise LineupRequestError(422, "新增線的內容不合格", errors)
            if pipeline_id in taken:
                raise LineupRequestError(409, f"線的 id「{pipeline_id}」已經有了")
            if len(orchestrator.lines) >= MAX_PIPELINES:
                raise LineupRequestError(409, f"一個專案最多 {MAX_PIPELINES} 條線，請先刪掉一條")
            mode, session = payload.get("mode", "seats"), payload.get("session")
            if mode == "session":
                if problem := self._session_line_problem(project_id):
                    raise LineupRequestError(409, problem)
                lineup = session_lineup(pipeline_id, session_settings(session))
            else:
                lineup = self._lineup_of(project_id, payload["seats"], pipeline_id)
                if seat_errors := lineup_errors(lineup):
                    raise InvalidLineup(seat_errors)
            name, route = payload["name"].strip(), payload.get("route")
            await self.lineup_repo.save_pipeline(
                project_id, PipelineRecord(pipeline_id, name, False, lineup.ids, route=route, mode=mode, session=session))
            try:
                await orchestrator.add_line(lineup, self._agent_instances[project_id], name=name, route=route,
                                            roster=self.roster_views(project_id), mode=mode, session=session)
            except BaseException:
                await self.lineup_repo.delete_pipeline(project_id, pipeline_id)
                raise
            self._pipeline_names.setdefault(project_id, {})[pipeline_id] = name
            logger.info("Project %s has a new line %s: %s", project_id, pipeline_id, list(lineup.ids))
        return self._pipeline_view(project_id, pipeline_id)

    async def remove_pipeline(self, project_id: str, pipeline_id: str) -> None:
        """``DELETE /pipelines/{pid}``: not the default line, nor one a task is busy on (409).

        Pending tasks that named it go to the default line when they start. ``KeyError`` when unknown.
        """

        orchestrator = await self._writable(project_id)
        async with self._lock_for(project_id):
            if not self._has_line(orchestrator, pipeline_id):
                raise KeyError(pipeline_id)
            if pipeline_id == orchestrator.default_pipeline_id:
                raise LineupRequestError(409, "預設線不能刪除")
            busy = orchestrator.busy_lines().get(pipeline_id)
            if busy is not None:
                raise LineupRequestError(409, f"任務 {busy} 正在這條線上，做完之後再刪")
            # The running line goes first: its busy check and its removal happen with no await in
            # between, so a task its worker picks up meanwhile either keeps it busy (409, nothing
            # deleted) or is handed to another line. Deleting the row first left a window in which
            # the row was gone while a task started on the line (QA gate H, F1).
            try:
                await orchestrator.remove_line(pipeline_id)
            except ValueError:
                busy = orchestrator.busy_lines().get(pipeline_id)
                detail = f"任務 {busy} 正在這條線上，做完之後再刪" if busy else "這條線有任務正在開始，做完之後再刪"
                raise LineupRequestError(409, detail) from None
            try:
                await self.lineup_repo.delete_pipeline(project_id, pipeline_id)
            except Exception:
                # The line no longer runs; its row comes back with it at the next start.
                logger.exception("Project %s: line %s stopped but its row could not be deleted", project_id, pipeline_id)
                raise
            self._pipeline_names.get(project_id, {}).pop(pipeline_id, None)
            self._line_agents.get(project_id, {}).pop(pipeline_id, None)
            await self._finish_leaving(project_id)  # an agent leaving that only sat here goes now
            logger.info("Project %s: line %s removed", project_id, pipeline_id)

    async def _request_every_line(self, project_id: str, orchestrator) -> str:
        """Ask every line for its seats again (an agent's kind, name or instance changed)."""

        effective = "now"
        for lineup in orchestrator.lines:
            seats = self._base_seats(orchestrator, lineup.pipeline_id)
            if await self._request_lineup(project_id, orchestrator, seats, lineup.pipeline_id) == "next_task":
                effective = "next_task"
        return effective

    # -- the lineup REST operations (plan §7.1, §7.1a, AC16-AC19) -----------------------------------
    # Writes are validated in full before anything is stored, run one at a time per project and
    # end in ``request_lineup`` (which alone writes ``pipelines``), so a refused request leaves no
    # row behind and a change waits for the running task like every other lineup change.

    def lineup_write_problem(self, project_id: str) -> str | None:
        """Why the lineup of a project can not be changed here, or ``None`` (plan D23, AC19)."""

        orchestrator = self.orchestrators.get(project_id)
        engine = orchestrator.engine if orchestrator is not None else config.get_pipeline_engine()
        if engine == "langgraph" and self._lineup_in_db():
            return None
        return (f"編制只能在 PIPELINE_ENGINE=langgraph 且 TASK_STORE=db 時修改"
                f"（目前是 {engine}＋{self.task_store}）；讀取不受影響")

    async def _writable(self, project_id: str) -> PipelineOrchestrator:
        problem = self.lineup_write_problem(project_id)
        if problem is not None:
            raise LineupRequestError(409, problem)
        await self.wait_ready(project_id)
        self._raise_if_init_failed(project_id)
        return self.orchestrators[project_id]

    async def _ready_for_reads(self, project_id: str) -> None:
        if self.task_store == "db":
            await self.wait_ready(project_id)

    def _view_of(self, project_id: str, agent_id: str) -> dict:
        return next(view for view in self.roster_views(project_id) if view["id"] == agent_id)

    @staticmethod
    def _base_seats(orchestrator: PipelineOrchestrator, pipeline_id: str | None = None) -> list[str]:
        """The seats a change of a line (the default one if not named) starts from: the waiting
        ones if any, else the running ones."""

        pid = pipeline_id or orchestrator.default_pipeline_id
        return list((orchestrator.pending_lineup_of(pid) or orchestrator.line(pid)).ids)

    @staticmethod
    def _busy_task_id(orchestrator) -> str | None:
        """A task some line is busy with: in flight, waiting at its gate, or restored at its gate
        after a restart and not resumed yet; ``None`` when every line is idle."""

        return orchestrator.busy_task_id()

    def _kind_change_problem(self, project_id: str, orchestrator, changed: dict[str, str]) -> str | None:
        """Why the ``kind`` of agents on the running seats can not change now, or ``None``.

        ``changed`` maps agent id -> new kind. A task restored after a restart is rebuilt on the
        stored records, so a seat it runs on keeps its kind until the line is idle.
        """

        by_id = {r.id: r for r in self._rosters.get(project_id, [])}
        on_a_seat = {seat_id for lineup in orchestrator.lines for seat_id in lineup.ids}
        seated = [agent_id for agent_id, kind in changed.items()
                  if agent_id in on_a_seat and agent_id in by_id and by_id[agent_id].kind != kind]
        busy = self._busy_task_id(orchestrator) if seated else None
        if busy is None:
            return None
        names = "、".join(f"「{by_id[agent_id].display_name}」" for agent_id in seated)
        return f"{names}正在任務 {busy} 的座位上，這張任務做完前不能改類型（kind）"

    async def _request_lineup(self, project_id: str, orchestrator, seat_ids,
                              pipeline_id: str = DEFAULT_PIPELINE_ID) -> str:
        if orchestrator.session_line(pipeline_id) is not None:  # no seats, but its lead may use the agents
            await orchestrator.announce_line(
                pipeline_id, self._pipeline_names[project_id][pipeline_id], self.roster_views(project_id))
            return "now"
        lineup = self._lineup_of(project_id, seat_ids, pipeline_id)
        return await orchestrator.request_lineup(
            lineup, self._agent_instances[project_id], roster=self.roster_views(project_id)
        )

    def _seat_errors(self, project_id: str, seat_ids, extra: AgentRecord | None = None, *,
                     leaving_ok: bool = False) -> list[dict]:
        records = {record.id: record for record in self._rosters.get(project_id, [])}
        if extra is not None:
            records[extra.id] = extra
        unknown = [seat_id for seat_id in seat_ids if seat_id not in records]
        if unknown:
            return [{"field": "seats", "message": f"沒有這個 agent：{'、'.join(unknown)}"}]
        if not leaving_ok and self._leaving_errors(project_id, seat_ids):
            return self._leaving_errors(project_id, seat_ids)
        return lineup_errors(Lineup(DEFAULT_PIPELINE_ID, tuple(self._seat_of(records[s]) for s in seat_ids)))

    async def agents_overview(self, project_id: str) -> dict:
        """``GET /agents``: the whole roster and the pipelines."""

        await self._ready_for_reads(project_id)
        return {"agents": self.roster_views(project_id), "pipelines": self.pipeline_views(project_id)}

    async def agent_detail(self, project_id: str, agent_id: str) -> dict | None:
        """``GET /agents/{id}``: the AgentView plus ``prompt``, ``llm_provider``, ``llm_model``."""

        await self._ready_for_reads(project_id)
        if project_id in self._rosters:
            record = next((r for r in self._rosters[project_id] if r.id == agent_id), None)
            agent = self._agent_instances[project_id].get(agent_id)
            prompt = None if record is None else record.system_prompt
        else:
            orchestrator = self.orchestrators.get(project_id)
            agent = orchestrator._agents.get(agent_id) if agent_id in _BUILTIN_SEAT and orchestrator else None
            prompt = None if agent is None else agent.config.system_prompt
        if agent is None or prompt is None:
            return None
        return {**self._view_of(project_id, agent_id), "prompt": prompt,
                "llm_provider": agent.config.llm_provider, "llm_model": agent.config.llm_model}

    async def export_lineup(self, project_id: str) -> str:
        """``GET /agents/export``: the section 4.3 YAML (file mode: the built-in three)."""

        await self._ready_for_reads(project_id)
        if project_id in self._rosters:
            settings = (await self.project_repo.get_settings(project_id) if self.project_repo else None) or {}
            # Agents leaving with the running task are already deleted for the user: an import of
            # this file must not bring them back, so they and the seats they leave are not in it.
            leaving = self._leaving.get(project_id, set())
            pipelines = [replace(p, seats=p.pending_seats or p.seats, pending_seats=None)
                         for p in await self.lineup_repo.list_pipelines(project_id)]
            return export_yaml([r for r in self._rosters[project_id] if r.id not in leaving], pipelines,
                               settings.get("llm", "mock"))
        orchestrator = self.orchestrators[project_id]
        records = [AgentRecord(seat.id, True, seat.kind, seat.display_name, seat.duty, seat.look,
                               orchestrator._agents[seat.id].config.system_prompt)
                   for seat in BUILTIN_SEATS]
        return export_yaml(records, [PipelineRecord(DEFAULT_PIPELINE_ID, DEFAULT_PIPELINE_NAME, True,
                                                    DEFAULT_LINEUP.ids)], "mock")

    async def create_agent(self, project_id: str, payload) -> tuple[dict, str]:
        """``POST /agents``: store a custom agent and seat it; ``(AgentView, effective)``."""

        orchestrator = await self._writable(project_id)
        if not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件")
        async with self._lock_for(project_id):
            records = self._rosters[project_id]
            taken = {r.id for r in records}
            errors = _field_errors(payload, _CREATE_FIELDS)
            agent_id = payload.get("id")
            if agent_id is None:
                agent_id = derive_agent_id(str(payload.get("display_name") or ""), taken | RESERVED_IDS)
            errors += validate_agent_fields(
                display_name=payload.get("display_name"), duty=payload.get("duty"), prompt=payload.get("prompt"),
                kind=payload.get("kind"), look=payload.get("look"),
                agent_id=agent_id if isinstance(agent_id, str) else "",
            )
            errors += validate_llm_choice(payload.get("llm"))
            if payload.get("kind") == "run":
                errors += validate_llm_for_kind("run", payload.get("llm"))
                if not self.execution_settings(project_id).enabled:
                    errors.append({"field": "kind", "message": "這個專案還沒有啟用執行站，請先在「執行環境」啟用"})
            pipeline_id = payload.get("pipeline_id", orchestrator.default_pipeline_id)
            if not isinstance(pipeline_id, str) or not self._has_line(orchestrator, pipeline_id):
                errors.append({"field": "pipeline_id", "message": f"沒有這條線：{payload.get('pipeline_id')}"})
                pipeline_id = orchestrator.default_pipeline_id
            seats = self._base_seats(orchestrator, pipeline_id)
            after = payload.get("after")
            if "after" in payload and after is not None and after not in seats:
                errors.append({"field": "after", "message": f"「{after}」不在這條線上"})
            if errors:
                raise LineupRequestError(422, "新增 agent 的內容不合格", errors)
            if agent_id in taken:
                raise LineupRequestError(409, f"id「{agent_id}」已經有人用了")
            if sum(not r.builtin for r in records) >= MAX_CUSTOM_AGENTS:
                raise LineupRequestError(409, f"自訂 agent 最多 {MAX_CUSTOM_AGENTS} 個，請先移除一位")
            if "after" not in payload:
                seats.append(agent_id)
            else:
                seats.insert(0 if after is None else seats.index(after) + 1, agent_id)
            record = AgentRecord(agent_id, False, payload["kind"], payload["display_name"], payload["duty"],
                                 payload["look"], payload.get("prompt") or "", llm=payload.get("llm"))
            on_seats = orchestrator.session_line(pipeline_id) is None  # else the agent is only there for the lead
            seat_errors = self._seat_errors(project_id, seats, extra=record) if on_seats else []
            if seat_errors:
                raise LineupRequestError(422, "這個座位排不進去", seat_errors)
            if not await self.lineup_repo.insert_agent(project_id, record):
                raise LineupRequestError(409, f"id「{agent_id}」已經有人用了")
            try:
                await self._refresh_roster(project_id)
                effective = await self._request_lineup(project_id, orchestrator, seats, pipeline_id)
            except BaseException:
                await self.lineup_repo.delete_agent(project_id, agent_id)
                await self._refresh_roster(project_id)
                raise
            return self._view_of(project_id, agent_id), effective

    async def update_agent(self, project_id: str, agent_id: str, payload) -> tuple[dict, str]:
        """``PUT /agents/{id}``; built-ins may change only ``prompt`` and ``llm``."""

        orchestrator = await self._writable(project_id)
        if not isinstance(payload, dict):
            raise LineupRequestError(422, "請求內容必須是 JSON 物件")
        async with self._lock_for(project_id):
            record = next((r for r in self._rosters[project_id] if r.id == agent_id), None)
            if record is None:
                raise LineupRequestError(404, f"找不到 agent：{agent_id}")
            if agent_id in self._leaving.get(project_id, ()):
                raise LineupRequestError(409, f"「{record.display_name}」已經刪除，這張任務做完就離開")
            errors = _field_errors(payload, _UPDATE_FIELDS)
            if record.builtin and not errors and set(payload) - _BUILTIN_UPDATE_FIELDS:
                errors.append({"field": sorted(set(payload) - _BUILTIN_UPDATE_FIELDS)[0],
                               "message": "內建 agent 只能修改 prompt 與 llm"})
            fields = {
                "display_name": payload.get("display_name", record.display_name),
                "duty": payload.get("duty", record.duty),
                "kind": payload.get("kind", record.kind),
                "look": payload.get("look", record.look),
            }
            errors += validate_agent_fields(
                prompt=payload.get("prompt", None if fields["kind"] == "run" else "-"), **fields)
            if "llm" in payload:
                errors += validate_llm_choice(payload["llm"])
            if fields["kind"] == "run":
                errors += validate_llm_for_kind("run", payload.get("llm"))
                if record.kind != "run" and not self.execution_settings(project_id).enabled:
                    errors.append({"field": "kind", "message": "這個專案還沒有啟用執行站，請先在「執行環境」啟用"})
            if errors:
                raise LineupRequestError(422, "修改 agent 的內容不合格", errors)
            if "kind" in payload:
                problem = self._kind_change_problem(project_id, orchestrator, {agent_id: payload["kind"]})
                if problem is not None:
                    raise LineupRequestError(409, problem)
            changes = {key: payload[key] for key in ("display_name", "duty", "kind", "look", "llm") if key in payload}
            if "prompt" in payload:
                changes["system_prompt"] = payload["prompt"]
            if fields["kind"] == "run" and record.kind != "run":
                changes.update(system_prompt="", llm=None)  # a station that calls no LLM has neither
            updated = replace(record, **changes)
            every = {ids for lineup in orchestrator.lines
                     for ids in (lineup.ids, tuple(self._base_seats(orchestrator, lineup.pipeline_id)))}
            for seat_ids in every:
                if agent_id in seat_ids:
                    seat_errors = self._seat_errors(project_id, seat_ids, extra=updated, leaving_ok=True)
                    if seat_errors:
                        raise LineupRequestError(409, "改了之後，有編制會排不起來", seat_errors)
            await self.lineup_repo.update_agent(project_id, agent_id, **changes)
            try:
                await self._refresh_roster(project_id)
                effective = await self._request_every_line(project_id, orchestrator)
            except BaseException:
                await self.lineup_repo.update_agent(
                    project_id, agent_id, **{key: getattr(record, key) for key in changes})
                await self._refresh_roster(project_id)
                raise
            if "llm" in changes:
                await self._publish_llm_updated(project_id, effective)
            return self._view_of(project_id, agent_id), effective

    async def delete_agent(self, project_id: str, agent_id: str) -> str:
        """``DELETE /agents/{id}`` (custom only): off every seat (perhaps with the next task), then gone."""

        orchestrator = await self._writable(project_id)
        async with self._lock_for(project_id):
            record = next((r for r in self._rosters[project_id] if r.id == agent_id), None)
            if record is None:
                raise LineupRequestError(404, f"找不到 agent：{agent_id}")
            if record.builtin:
                raise LineupRequestError(409, "內建 agent 不能刪除（可以把他從座位上移走）")
            leaving = self._leaving.setdefault(project_id, set())
            if agent_id in leaving:
                return "next_task"  # already leaving with the running task: nothing changes
            # Off every line that seats him (live-action-hud plan 10.1).
            changes: dict[str, list[str]] = {}
            for lineup in orchestrator.lines:
                base = self._base_seats(orchestrator, lineup.pipeline_id)
                if agent_id in base:
                    changes[lineup.pipeline_id] = [s for s in base if s != agent_id]
            for pid, seats in changes.items():
                seat_errors = self._seat_errors(project_id, seats)
                if seat_errors:
                    where = "這條線" if len(orchestrator.lines) == 1 else f"線「{pid}」"
                    raise LineupRequestError(409, f"移走他之後{where}排不起來", seat_errors)
            # The row stays while a task still runs on the agent (also across a restart): it is
            # deleted when the lineup without it is applied, by _finish_leaving.
            leaving.add(agent_id)
            await self.lineup_repo.set_leaving(project_id, sorted(leaving))
            effective = "now"
            try:
                for pid, seats in changes.items():
                    if await self._request_lineup(project_id, orchestrator, seats, pid) == "next_task":
                        effective = "next_task"
            except BaseException:
                leaving.discard(agent_id)
                await self.lineup_repo.set_leaving(project_id, sorted(leaving))
                raise
            await self._finish_leaving(project_id)  # gone at once when no running seat has it
            return effective

    async def import_lineup(self, project_id: str, text: str) -> tuple[dict, str]:
        """``POST /agents/import``: replace the whole roster (one transaction); the seats follow
        through ``request_lineup`` (deferred while a task runs)."""

        orchestrator = await self._writable(project_id)
        # No task begins meanwhile: a line found idle here must still be so once the tables are replaced.
        async with self._lock_for(project_id), orchestrator.holding_queue():
            try:
                plan = parse_import(text, self._rosters[project_id])
            except LineupImportError as exc:
                raise LineupRequestError(422, "編制 YAML 不合格", exc.errors) from None
            default = orchestrator.default_pipeline_id
            target = next(p for p in plan.pipelines if p.is_default)
            if target.id != default:
                raise LineupRequestError(422, "編制 YAML 不合格", [{
                    "field": "pipelines", "message": f"預設線的 id 必須是 {default}"}])
            current = {lineup.pipeline_id: lineup for lineup in orchestrator.lines}
            removed = [pid for pid in current if pid not in {p.id for p in plan.pipelines}]
            busy = orchestrator.busy_lines()
            if busy_removed := [pid for pid in removed if pid in busy]:
                raise LineupRequestError(409, f"任務 {busy[busy_removed[0]]} 正在線「{busy_removed[0]}」上，"
                                              "這份 YAML 會刪掉這條線，請等任務做完")
            changed = {p.id for p in plan.pipelines if p.id in current
                       and (p.mode == "session") != (orchestrator.session_line(p.id) is not None)}
            if busy_changed := sorted(changed & set(busy)):
                raise LineupRequestError(409, f"任務 {busy[busy_changed[0]]} 正在線「{busy_changed[0]}」上，"
                                              "這份 YAML 會切換它的模式，請等任務做完")
            if any(p.mode == "session" for p in plan.pipelines) and not self.session_status()["ok"]:
                raise LineupRequestError(409, f"現在不能使用 session 線：{self.session_status()['reason']}")
            problem = self._kind_change_problem(
                project_id, orchestrator, {r.id: r.kind for r in plan.agents if not r.builtin})
            if problem is not None:
                raise LineupRequestError(409, problem)
            # The table keeps the seats that run now on an existing line; request_lineup records the
            # new ones. A new line is stored as it comes and added once the roster is rebuilt.
            stored = [replace(p, seats=current[p.id].ids, pending_seats=None) if p.id in current.keys() - changed else p
                      for p in plan.pipelines]
            # Custom agents the running seats still need but the import drops stay (leaving)
            # until the new seats are applied, like a DELETE.
            new_ids = {r.id for r in plan.agents}
            seated = {seat_id for lineup in current.values() for seat_id in lineup.ids}
            kept = [r for r in self._rosters[project_id]
                    if not r.builtin and r.id in seated and r.id not in new_ids]
            await self.lineup_repo.replace_all(project_id, [*plan.agents, *kept], stored,
                                               project_llm=plan.project_llm)
            self._leaving[project_id] = {r.id for r in kept}
            await self.lineup_repo.set_leaving(project_id, sorted(self._leaving[project_id]))
            self._pipeline_names[project_id] = {p.id: p.name for p in plan.pipelines}
            for pid in removed:
                await orchestrator.remove_line(pid)
            await self._refresh_roster(project_id)
            effective = "now"
            for p in plan.pipelines:
                lineup = (session_lineup(p.id, session_settings(p.session)) if p.mode == "session"
                          else self._lineup_of(project_id, p.seats, p.id))
                if p.id in changed:
                    orchestrator.set_route(p.id, p.route)
                    await orchestrator.replace_line(lineup, self._agent_instances[project_id], name=p.name, mode=p.mode,
                                                    session=p.session, roster=self.roster_views(project_id))
                elif p.id in current:
                    if p.mode == "session":
                        orchestrator.session_line(p.id).configure(p.session)
                    if await self._request_lineup(project_id, orchestrator, p.seats, p.id) == "next_task":
                        effective = "next_task"
                    orchestrator.set_route(p.id, p.route)
                else:
                    await orchestrator.add_line(lineup, self._agent_instances[project_id], name=p.name, route=p.route,
                                                roster=self.roster_views(project_id), mode=p.mode, session=p.session)
            await self._finish_leaving(project_id)
            return {"agents": self.roster_views(project_id), "pipelines": self.pipeline_views(project_id)}, effective

    # -- staffing proposals (plan section 8, D19) -----------------------------------------------------

    async def staffing_service(self, project_id: str):
        """The staffing service, once the project is ready for roster changes (else 409)."""

        orchestrator = await self._writable(project_id)
        if orchestrator.session_line(orchestrator.default_pipeline_id) is not None:
            raise LineupRequestError(409, "預設線是 session 線，由 lead 自己決定分工，不需要評估編制")
        if self.proposal_repo is None:
            raise LineupRequestError(409, "沒有提案資料表，不能評估編制")
        if self._staffing is None:
            # Imported here: it loads langgraph, which the legacy engine never does (AC23).
            from core.staffing_ops import RuntimeStaffingOps
            from core.staffing_service import StaffingService

            self._staffing = StaffingService(
                repo=self.proposal_repo, ops=RuntimeStaffingOps(self), publish=self.event_bus.publish,
                checkpointer=self.checkpointer)
        return self._staffing

    def is_budget_paused(self, project_id: str) -> bool:
        return self.orchestrators[project_id].is_budget_paused()

    def custom_agents(self, project_id: str) -> dict[str, dict]:
        """The project's own agents; one that is being deleted has the kind ``LEAVING``."""

        leaving = self._leaving.get(project_id, ())
        return {r.id: {"kind": LEAVING if r.id in leaving else r.kind, "display_name": r.display_name, "duty": r.duty}
                for r in self._rosters.get(project_id, []) if not r.builtin}

    def default_seats(self, project_id: str) -> list[str]:
        return self._base_seats(self.orchestrators[project_id])

    @staticmethod
    def _staffing_records(seats: list[dict]) -> list[AgentRecord]:
        """The new agents of a proposal; a seat with only an id is somebody who is already there."""

        return [AgentRecord(s["id"], False, s["kind"], s["display_name"], s["duty"], s["look"], s["prompt"],
                            llm=s.get("llm")) for s in seats if "kind" in s]

    async def staffing_applied(self, project_id: str, seats: list[dict]) -> bool:
        """Whether the default line and its agents are what ``seats`` asks for (now or with the next task)."""

        orchestrator = await self._writable(project_id)
        async with self._lock_for(project_id):
            known = {r.id: r for r in self._rosters[project_id]}
            if self._base_seats(orchestrator) != [s["id"] for s in seats] or any(s["id"] not in known for s in seats):
                return False
            # A new agent's id was free when the proposal was accepted, so that it exists is enough:
            # somebody may have edited it since.
            return all(known[s["id"]].llm == s["llm"] for s in seats if "kind" not in s and "llm" in s)

    async def apply_staffing(self, project_id: str, seats: list[dict]) -> str:
        """Add a proposal's new agents and seat its line on the default pipeline.

        ``seats`` passed ``models.staffing.validate_proposal``. The agents and the seats are written in
        one transaction, the seats as pending ones: ``request_lineup`` then applies them, and after a
        crash in between the next start does. Agents that lose their seat stay on the bench.
        """

        orchestrator = await self._writable(project_id)
        line = orchestrator.default_pipeline_id
        if orchestrator.session_line(line) is not None:
            raise LineupRequestError(409, "預設線現在是 session 線，不能套用編制提案")
        seat_ids = [s["id"] for s in seats]
        async with self._lock_for(project_id):
            before = self._rosters[project_id]
            seats_before = {l.pipeline_id: self._base_seats(orchestrator, l.pipeline_id) for l in orchestrator.lines}
            new = self._staffing_records(seats)
            taken = {r.id for r in new} & {r.id for r in before}
            if taken:
                raise LineupRequestError(409, "有 agent 的 id 已經有人用了", [
                    {"field": f"seats[{seat_ids.index(i)}].id", "message": f"已經有「{i}」這個 agent 了，請換一個 id"}
                    for i in sorted(taken)])
            llms = {s["id"]: s["llm"] for s in seats if "kind" not in s and "llm" in s}
            after = [replace(r, llm=llms.get(r.id, r.llm)) for r in before] + new
            known = {r.id: r for r in after}
            gone = [i for i in seat_ids if i not in known]  # deleted while the proposal waited
            errors = [{"field": f"seats[{seat_ids.index(i)}].id", "message": f"已經沒有「{i}」這個 agent 了"}
                      for i in gone] or self._leaving_errors(project_id, seat_ids) or lineup_errors(
                          Lineup(line, tuple(self._seat_of(known[i]) for i in seat_ids)))
            if errors:
                raise LineupRequestError(422, "座位安排不合格", errors)
            pipelines = await self.lineup_repo.list_pipelines(project_id)
            await self.lineup_repo.replace_all(
                project_id, after, [replace(p, pending_seats=tuple(seat_ids)) if p.id == line else p for p in pipelines])
            try:
                await self._refresh_roster(project_id)
                effective = await self._request_lineup(project_id, orchestrator, seat_ids, line)
                for other, other_seats in seats_before.items() if llms else ():
                    if other != line:  # it runs on its own copies of the agents, built with the old model
                        await self._request_lineup(project_id, orchestrator, other_seats, other)
                return effective
            except BaseException:
                await self.lineup_repo.replace_all(project_id, before, pipelines)
                await self._refresh_roster(project_id)
                # The lines in memory may have moved on already, to new seats or to agents built with
                # the refused model: give every line its old seats and the agents just rebuilt.
                for pid, old_seats in seats_before.items():
                    try:
                        await self._request_lineup(project_id, orchestrator, old_seats, pid)
                    except Exception:  # memory is changed first, so only the write failed; the row is right
                        logger.exception("Rolling back line %s of project %s", pid, project_id)
                raise

    # -- AgentView / PipelineView (plan §6.3, §7.1a) -------------------------------------------------

    def roster_views(self, project_id: str) -> list[dict]:
        """The project's whole roster as AgentView dicts (seated or not)."""

        if project_id in self._rosters:
            effective = self._effective.get(project_id, {})
            return [
                AgentView.from_seat(
                    self._seat_of(record), llm=record.llm,
                    effective_llm=effective.get(record.id) or self._resolve(project_id, record.llm).to_dict(),
                ).to_dict()
                for record in self._rosters[project_id]
            ]
        orchestrator = self.orchestrators.get(project_id)
        agents = orchestrator._agents if orchestrator is not None else {}
        return [
            AgentView.from_seat(seat, llm=None, effective_llm=self._effective_llm(agents.get(seat.id), None)).to_dict()
            for seat in BUILTIN_SEATS
        ]

    @staticmethod
    def _effective_llm(agent: BaseAgent | None, llm) -> dict:
        """File mode (agents from their YAML files): what the agent's client really is.

        The Mock reasons follow :func:`resolve_llm`: ``FORCE_MOCK`` first, then a Mock chosen in
        the YAML, else a real provider that fell back to the Mock (no key).
        """

        client = getattr(agent, "llm_client", None)
        mock = client is None or bool(getattr(client, "is_mock", True))
        reason = None
        if mock:
            configured = getattr(getattr(agent, "config", None), "llm_provider", "mock")
            if config.is_force_mock():
                reason = "force_mock"
            elif configured == "mock":
                reason = "configured_mock"
            else:
                reason = "missing_key"
        return {
            "provider": "mock" if mock else getattr(client, "provider", "unknown"),
            "model": "mock-model" if mock else getattr(client, "model", "unknown"),
            "source": "project" if llm is None else "agent",
            "mock_reason": reason,
        }

    def pipeline_views(self, project_id: str) -> list[dict]:
        """``[PipelineView]``: the seats running now and the ones waiting for the next task."""

        orchestrator = self.orchestrators.get(project_id)
        names = self._pipeline_names.get(project_id, {})
        views = []
        for lineup in orchestrator.lines if orchestrator is not None else (DEFAULT_LINEUP,):
            pending = orchestrator.pending_lineup_of(lineup.pipeline_id) if orchestrator is not None else None
            views.append({
                "id": lineup.pipeline_id,
                "name": names.get(lineup.pipeline_id, DEFAULT_PIPELINE_NAME),
                "seats": list(lineup.ids),
                "pending_seats": None if pending is None else list(pending.ids),
                # Several lines (plan 10.1; Task 43).
                "is_default": orchestrator is None or lineup.pipeline_id == orchestrator.default_pipeline_id,
                "route": None if orchestrator is None else orchestrator.route_of(lineup.pipeline_id),
                **(line.view() | {"running": line.now()} if orchestrator is not None and (
                    line := orchestrator.session_line(lineup.pipeline_id)) else {}),
            })
        return views

    async def _recover_in_flight(self, project_id: str) -> None:
        """Deal with the tasks the previous process left in flight (plan D3 (1), D7).

        ``awaiting_approval`` tasks whose graph the checkpointer still holds at the gate
        (``PIPELINE_CHECKPOINTER=postgres``) get their gate back: the orchestrator registers it
        and its worker resumes the task before anything else, with no event re-sent and the
        history run left open (the recorder continues it). ``in_progress`` tasks stopped inside a
        station go on from that station the same way (phase 2b): the stations before it do not run
        again, the interrupted one does, and is billed again. The rest is marked failed, and any
        unfinished history run closed with the reason: no checkpoint (the in-memory checkpointer
        died with the process), stopped between two stations, resumed too
        often already, a paused budget, or an error while restoring that task.
        """

        orchestrator = self.orchestrators[project_id]
        for status, reason in (
            (Status.IN_PROGRESS, REASON_INTERRUPTED),
            (Status.AWAITING_APPROVAL, REASON_GATE_LOST),
        ):
            for task in await self.task_repo.list_tasks(project_id, statuses=[status]):
                try:
                    if await self._restore(project_id, orchestrator, task):
                        continue
                except Exception:  # one task that can not be read back never keeps the project idle
                    logger.exception("Could not restore task %s of project %s", task.id, project_id)
                await self.task_repo.set_status(project_id, task.id, Status.FAILED)
                if self.run_repo is not None:
                    await self.run_repo.supersede_open_runs(
                        project_id, task.id, reason=reason, finished_at=datetime.now()
                    )
                logger.warning("Task %s of project %s marked failed: %s", task.id, project_id, reason)

    async def _restore(self, project_id: str, orchestrator, task: Task) -> bool:
        """Put one interrupted task back on its line; ``False`` when it has to be marked failed."""

        if task.status is Status.AWAITING_APPROVAL:
            if not await orchestrator.restore_gate(task):
                return False
            logger.info("Task %s of project %s waits at its approval gate again", task.id, project_id)
            return True
        # Going on would spend: the user reruns it when the pause is lifted.
        if orchestrator.is_budget_paused() and not await orchestrator.costs_nothing_more(task):
            logger.warning("Task %s of project %s is not resumed: the budget is paused", task.id, project_id)
            return False
        run = await self.run_repo.find_open_run(project_id, task.id) if self.run_repo is not None else None
        found = await orchestrator.restore_interrupted(task, run.started_at if run is not None else None)
        if found is None:
            return False
        station, again = found
        if again and self.history is not None:
            self.history.mark_redone(project_id, task.id, station)
        logger.info("Task %s of project %s goes on from station %s after the restart", task.id, project_id, station)
        return True

    def _file_changed_handler(self, project_id: str):
        """Watcher callback (watchdog thread): hand the changed file to the event loop."""

        def handler(path: Path) -> None:
            loop = self._loop
            if loop is None or not loop.is_running():
                return
            future = asyncio.run_coroutine_threadsafe(self._import_changed(project_id, path), loop)
            future.add_done_callback(self._log_import_failure)

        return handler

    @staticmethod
    def _log_import_failure(future) -> None:
        if not future.cancelled() and future.exception() is not None:
            logger.error("Importing a changed task file failed", exc_info=future.exception())

    def _enqueue_found(self, project_id: str, orchestrator, tasks) -> None:
        """Queue pending tasks found in the database or in a changed task file, or hold them back."""

        if not tasks:
            return
        if config.is_auto_start_tasks():
            for task in tasks:
                orchestrator.enqueue(task)
            logger.info("Enqueued %d pending task(s) for project %s", len(tasks), project_id)
            return
        self._held.setdefault(project_id, set()).update(t.id for t in tasks)
        logger.info("AUTO_START_TASKS is off: %d pending task(s) of project %s wait to be started",
                    len(tasks), project_id)

    def is_startable(self, project_id: str, task_id: str) -> bool:
        """True for a pending task that is being held back (see ``start_task``)."""

        return task_id in self._held.get(project_id, ())

    async def start_task(self, project_id: str, task_id: str) -> Task:
        """DB mode: enqueue a pending task that ``AUTO_START_TASKS=off`` held back.

        Raises ``KeyError`` for an unknown task, ``ValueError`` when it is not being held (already
        queued, running or finished: starting it again would run it twice) and
        ``ProjectInitFailedError`` when the project's startup failed.
        """

        await self.wait_ready(project_id)
        self._raise_if_init_failed(project_id)
        async with self._lock_for(project_id):
            task = await self.task_repo.get(project_id, task_id)
            if task is None:
                raise KeyError(task_id)
            if task_id not in self._held.get(project_id, ()) or task.status is not Status.PENDING:
                raise ValueError(f"Task {task_id} is not waiting to be started")
            self._held[project_id].discard(task_id)
            self.orchestrators[project_id].enqueue(task)
            await self._refresh_task_cache(project_id)
        return task

    async def cancel_task(self, project_id: str, task_id: str) -> Task | None:
        """DB mode: take a task that has not started out of the to-do tray (plan section 17, O2).

        A task that never ran is removed (``None``). One that waits to be run again keeps its history:
        only the rerun is called off, and the task is returned with the result it had. Raises
        ``KeyError`` for an unknown task, ``ValueError`` once a worker has taken it and
        ``ProjectInitFailedError`` when the project's startup failed.
        """

        await self.wait_ready(project_id)
        self._raise_if_init_failed(project_id)
        async with self._lock_for(project_id):
            orchestrator = self.orchestrators[project_id]
            async with orchestrator.holding_queue():
                task = await self.task_repo.get(project_id, task_id)
                if task is None:
                    raise KeyError(task_id)
                if task.status is not Status.PENDING or orchestrator.has_begun(task_id):
                    raise ValueError(f"Task {task_id} has started; it can not be cancelled")
                runs = await self.run_repo.list_runs(project_id, task_id) if self.run_repo is not None else []
                fresh = None
                if runs:  # it ran before (rerun_task makes sure of a run); a run cut short is a failed one
                    last = next((r for r in runs if r.outcome is not None), None)
                    fresh = task.model_copy(update={
                        "status": Status(last.outcome) if last is not None else Status.FAILED,
                        "rework_count": last.rework_count if last is not None else 0,
                    })
                    done = await self.task_repo.cancel_pending(
                        project_id, task_id, back_to=fresh.status, rework_count=fresh.rework_count)
                else:
                    done = await self.task_repo.cancel_pending(project_id, task_id)
                if not done:
                    raise ValueError(f"Task {task_id} has started; it can not be cancelled")
                orchestrator.drop_queued(task_id)
                self._held.get(project_id, set()).discard(task_id)
            # It is cancelled now, whatever happens below: tell every window in any case.
            others = [t for t in self._task_cache.get(project_id, []) if t.id != task_id]
            self._task_cache[project_id] = others if fresh is None else [*others, fresh]
            try:
                if any(r.outcome is None for r in runs):
                    await self.run_repo.supersede_open_runs(
                        project_id, task_id, reason="cancelled", finished_at=datetime.now())
                await self._refresh_task_cache(project_id)
            except Exception:
                logger.exception("Could not reload project %s after cancelling task %s", project_id, task_id)
        await self.event_bus.publish(project_id, EVENT_TASK_CANCELLED, {
            "task_id": task_id,
            "task": None if fresh is None else fresh.model_dump(mode="json"),
            "queue_size": orchestrator.queue_size,
            "history_counts": self.history_counts(project_id),
        })
        return fresh

    async def _import_changed(self, project_id: str, path: Path) -> None:
        """Import one changed file and enqueue whatever is newly pending (on the event loop)."""

        orchestrator = self.orchestrators.get(project_id)
        if orchestrator is None or not path.is_file():
            return
        async with self._lock_for(project_id):
            result = await TaskImporter(self.task_repo, project_id).import_file(path)
            self._enqueue_found(project_id, orchestrator, result.to_enqueue)
            await self._refresh_task_cache(project_id)

    async def _refresh_task_cache(self, project_id: str) -> None:
        """DB mode: reload the task cache and recount done / failed from it.

        The database is the source of truth (plan D3): the counters are the number of tasks in
        those states, not a tally of completions, so a rerun task is not counted twice and a
        restart gives the same numbers.
        """

        tasks = await self.task_repo.list_tasks(project_id)
        self._task_cache[project_id] = tasks
        orchestrator = self.orchestrators.get(project_id)
        if orchestrator is not None:
            orchestrator.done_count = sum(1 for t in tasks if t.status is Status.DONE)
            orchestrator.failed_count = sum(1 for t in tasks if t.status is Status.FAILED)

    # -- DB mode: operations used by the REST layer ---------------------------------------------
    # The endpoints are synchronous (they run in a threadpool), the repositories are async and
    # belong to the event loop: run_on_loop bridges the two.

    def run_on_loop(self, coro, timeout: float = 30.0):
        """Run ``coro`` on the runtime's event loop and wait for its result (from a worker thread)."""

        if self._loop is None or not self._loop.is_running():
            coro.close()
            raise RuntimeError("the runtime's event loop is not running")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def create_task(
        self,
        project_id: str,
        title: str,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        approval: Approval = Approval.NONE,
        pipeline_id: str | None = None,
    ) -> Task:
        """DB mode: store a task created from the UI and enqueue it (tasks.yaml is not involved).

        ``pipeline_id`` names the task's line (plan 10.1); ``None`` leaves it to the rules.
        Raises ``ValueError`` for an empty title or a line the project does not have and
        ``ProjectInitFailedError`` when the project's startup failed (nothing is stored then).
        """

        await self.wait_ready(project_id)  # never race the startup enqueue of this project
        self._raise_if_init_failed(project_id)
        async with self._lock_for(project_id):
            if pipeline_id is not None and not self._has_line(self.orchestrators[project_id], pipeline_id):
                raise ValueError(f"沒有這條線：{pipeline_id}")
            task = await self.task_repo.create(project_id, title, description, priority, approval,
                                               pipeline_id=pipeline_id)
            self.orchestrators[project_id].enqueue(task)
            await self._refresh_task_cache(project_id)
        return task

    async def rerun_task(self, project_id: str, task_id: str) -> Task:
        """DB mode: put a finished task back in the to-do tray and enqueue it again.

        Raises ``KeyError`` for an unknown task, ``ValueError`` unless it is done or failed and
        ``ProjectInitFailedError`` when the project's startup failed.
        """

        await self.wait_ready(project_id)
        self._raise_if_init_failed(project_id)
        async with self._lock_for(project_id):
            task = await self.task_repo.get(project_id, task_id)
            if task is None:
                raise KeyError(task_id)
            if task.status not in (Status.DONE, Status.FAILED):
                raise ValueError(f"Task {task_id} is {task.status.value}; only done or failed tasks can be rerun")
            runs = await self.run_repo.list_runs(project_id, task_id) if self.run_repo is not None else []
            if self.run_repo is not None and (not runs or runs[0].outcome is None):
                # Finished without that on record (from before the history, or the write failed): keep its
                # result, which the new status overwrites and which calling off the rerun brings back.
                run = runs[0] if runs else await self.run_repo.open_run(
                    project_id, task_id, started_at=task.updated_at, imported=True)
                await self.run_repo.finish_run(run.id, outcome=task.status.value, finished_at=task.updated_at,
                                               rework_count=task.rework_count)
            await self.task_repo.set_rework_count(project_id, task_id, 0)
            await self.task_repo.set_status(project_id, task_id, Status.PENDING)
            fresh = await self.task_repo.get(project_id, task_id)
            self.orchestrators[project_id].enqueue(fresh)
            await self._refresh_task_cache(project_id)
        return fresh

    def _raise_if_init_failed(self, project_id: str) -> None:
        # Without a worker an accepted task would stay pending forever: refuse it instead.
        if project_id in self._init_failed:
            raise ProjectInitFailedError(project_id)

    async def list_tasks_db(self, project_id: str) -> list[Task]:
        return await self.task_repo.list_tasks(project_id)

    async def get_task_db(self, project_id: str, task_id: str) -> Task | None:
        return await self.task_repo.get(project_id, task_id)

    # -- sticky-note history (plan D20, §7 GET /history, §7.1a) ---------------------------------

    def live_state(self, project_id: str) -> LiveState:
        """What the project's orchestrator is doing now (overrides the stored statuses)."""

        orchestrator = self.orchestrators.get(project_id)
        if orchestrator is None:
            return LiveState()
        return LiveState(running=orchestrator.running_task_ids(), awaiting=orchestrator.awaiting_task_ids())

    def current_seats(self, project_id: str) -> list[dict]:
        """The seats the project runs now, as seat snapshots (``task_runs.seats``, plan D20)."""

        orchestrator = self.orchestrators.get(project_id)
        if orchestrator is None:
            return [dict(s) for s in DEFAULT_SEATS]
        pid = orchestrator.current_pipeline_id
        lineup = orchestrator.line(pid) if pid in {l.pipeline_id for l in orchestrator.lines} else orchestrator.lineup
        return [seat.snapshot() for seat in lineup.seats]

    def line_seats(self, project_id: str, pipeline_id: str) -> list[dict]:
        """The seats a line runs now, as seat snapshots (``task_runs.seats`` of a run on it)."""

        orchestrator = self.orchestrators.get(project_id)
        if orchestrator is None or not self._has_line(orchestrator, pipeline_id):
            return self.current_seats(project_id)
        return [seat.snapshot() for seat in orchestrator.line(pipeline_id).seats]

    def current_pipeline_id(self, project_id: str) -> str | None:
        """The line of the task in flight (``task_runs.pipeline_id``), or ``None``."""

        orchestrator = self.orchestrators.get(project_id)
        return None if orchestrator is None else orchestrator.current_pipeline_id

    def _history_run_repo(self) -> RunRepository | None:
        return self.run_repo if self.task_store == "db" else None

    async def list_history(self, project_id: str, **filters) -> dict:
        """``GET /history`` of one project; ``filters`` are those of :func:`build_history`."""

        if self.task_store == "db":
            await self.wait_ready(project_id)
            tasks = await self.task_repo.list_tasks(project_id)
        else:
            tasks = await asyncio.to_thread(self.load_tasks, project_id)
        return await build_history(
            tasks,
            project_id=project_id,
            run_repo=self._history_run_repo(),
            project_path=self.project_path(project_id),
            live=self.live_state(project_id),
            current_seats=self.current_seats(project_id),
            **filters,
        )

    async def task_runs(self, project_id: str, task_id: str) -> list[dict]:
        """The task detail's ``runs`` (newest first); ``[]`` in file mode."""

        return await task_runs_view(self._history_run_repo(), project_id, task_id)

    def history_counts(self, project_id: str) -> dict[str, int]:
        """Snapshot ``history_counts``: tasks per note-wall state (DB mode: from the task cache)."""

        return count_statuses(self.load_tasks(project_id), self.live_state(project_id))

    # -- event plumbing -----------------------------------------------------------

    def _make_event_forwarder(self, project_id: str, pipeline_id: str | None = None):
        async def forward(event: str, data: dict) -> None:
            # Budget alerts raised by the pipeline are system-wide DevOps
            # alerts: record them in history and broadcast to every client so
            # the DevOps panel shows them like any other alert (task 16). They are not
            # project events, so they do not go through the event bus.
            if event == EVENT_DEVOPS_ALERT:
                self.recent_alerts.append(data)
                await self.ws_manager.broadcast_all(EVENT_DEVOPS_ALERT, data)
                return
            if event in _USAGE_SUM_EVENTS and self.usage_tracker.unsaved_count:
                await self.usage_tracker.aflush()  # rows a failed write kept, before the re-sum
            if self.history is not None:
                # Before the bus publishes it, so the history already has it (never raises).
                await self.history.handle(project_id, event, data, pipeline_id)
            if event == EVENT_TASK_CREATED and pipeline_id is not None:
                self._task_lines.setdefault(project_id, {})[data["task"]["id"]] = pipeline_id
            if event in _TASK_END_EVENTS:
                self._forget_live(project_id, task_id=(data.get("task") or {}).get("id"))
            if self.task_store == "db" and event in _TASK_STATE_EVENTS:
                # The status was stored before the event was emitted, so the database is current.
                await self._refresh_task_cache(project_id)
                orchestrator = self.orchestrators.get(project_id)
                if orchestrator is not None and event in _TASK_END_EVENTS:
                    # The event's counter is the database's count too (the orchestrator's own
                    # tally may be off by one while a concurrent refresh ran).
                    key = "done_count" if event == "task:completed" else "failed_count"
                    if key in data:
                        data[key] = getattr(orchestrator, key)
            elif self.task_store == "db" and event == "station:update":
                # A task goes to work after its ``task:created``; who connects now must see it at work.
                for t in self._task_cache.get(project_id, []):
                    if t.id == data["task"]["id"]:
                        t.status, t.rework_count = Status(data["task"]["status"]), data["task"]["rework_count"]
            await self.event_bus.publish(project_id, event, data, **self._line_of(project_id, event, data, pipeline_id))

        return forward

    def _make_live_forwarder(self, project_id: str, pipeline_id: str | None = None):
        """The orchestrator's live channel (plan D16): to the event bus, never to the history."""

        async def forward_live(event: str, data: dict) -> None:
            if event == EVENT_AGENT_PHASE:
                self._live.setdefault(project_id, {})[self._live_key(project_id, pipeline_id, data["station"])] = {
                    "task_id": data.get("task_id"), "phase": data.get("phase"), "text": data.get("text"),
                }
            elif event == EVENT_AGENT_LEFT:
                self._live.get(project_id, {}).pop(self._live_key(project_id, pipeline_id, data.get("agent_id")), None)
            await self.event_bus.publish(project_id, event, data, **self._line_of(project_id, event, data, pipeline_id))

        return forward_live

    def _forget_live(self, project_id: str, *, task_id: str | None) -> None:
        live = self._live.get(project_id, {})
        for station in [s for s, entry in live.items() if entry.get("task_id") == task_id]:
            del live[station]

    def _line_of(self, project_id: str, event: str, data: dict, pipeline_id: str | None) -> dict:
        """``{"pipeline_id": ...}`` for an event of one line (``pipeline_id``, the line whose
        orchestrator sent it) of a project with several, else ``{}``: a project with one line sends
        its events exactly as before. ``pipeline:removed`` always names its line."""

        if event == EVENT_PIPELINE_REMOVED:
            return {"pipeline_id": data["pipeline_id"]}
        orchestrator = self.orchestrators.get(project_id)
        if pipeline_id is None or orchestrator is None or len(orchestrator.lines) < 2:
            return {}
        return {"pipeline_id": pipeline_id}

    def _live_key(self, project_id: str, pipeline_id: str | None, station: str | None) -> str | None:
        """Snapshot ``live`` key of a seat: the seat id on the default line, "<line>/<seat>" on
        another (as the HUD keys its desks), so two lines working the same agent never collide."""

        orchestrator = self.orchestrators.get(project_id)
        default = orchestrator.default_pipeline_id if orchestrator is not None else DEFAULT_PIPELINE_ID
        if station is None or pipeline_id is None or pipeline_id == default:
            return station
        return f"{pipeline_id}/{station}"

    async def _deliver_to_clients(self, project_id: str, event: str, data: dict,
                                  pipeline_id: str | None = None) -> None:
        """Event bus subscriber: send the event to the project's WebSocket clients."""

        # Only an event of one line of a project with several carries the line (plan 10.1).
        extra = {} if pipeline_id is None else {"pipeline_id": pipeline_id}
        await self.ws_manager.broadcast(project_id, event, data, **extra)

    async def _on_devops_alert(self, alert: DevOpsAlert) -> None:
        data = alert.to_event_data()
        self.recent_alerts.append(data)
        await self.ws_manager.broadcast_all(EVENT_DEVOPS_ALERT, data)

    def _total_failed_tasks(self) -> int:
        return sum(o.failed_count for o in self.orchestrators.values())

    # -- queries used by the API layer --------------------------------------------

    def list_projects(self) -> list[Project]:
        """Fresh scan of ``projects/`` (Requirement 1.4), enriched with state."""

        projects = scan_projects(self.projects_dir)
        for project in projects:
            tasks = self.load_tasks(project.id)
            project.task_count = len(tasks)
            project.active_task_count = sum(
                1 for t in tasks if t.status is Status.IN_PROGRESS
            )
            orchestrator = self.orchestrators.get(project.id)
            if orchestrator is not None:
                project.status = "running" if orchestrator.is_working() else "idle"
        return projects

    def load_tasks(self, project_id: str) -> list[Task]:
        """All tasks for a project from tasks.yaml plus TODO.md (Req 5.1, 5.3).

        DB mode: the tasks as the database has them, from a cache the runtime refreshes
        after every import and every task event (this method is synchronous, so it can not
        query; async code should call the repository instead).
        """

        if self.task_store == "db":
            return [t.model_copy() for t in self._task_cache.get(project_id, [])]
        path = self.project_path(project_id)
        tasks: list[Task] = []
        if (path / "tasks.yaml").is_file():
            tasks.extend(parse_tasks_yaml(path / "tasks.yaml"))
        if (path / "TODO.md").is_file():
            tasks.extend(parse_todo_md(path / "TODO.md"))
        return tasks

    def snapshot(self, project_id: str) -> dict:
        """Initial state pushed to a newly-connected WS client (Req 7.1)."""

        orchestrator = self.orchestrators.get(project_id)
        settings = self.settings_view(project_id)
        pipeline = (
            orchestrator.snapshot()
            if orchestrator is not None
            else {"project_id": project_id, "stations": {}, "queue_size": 0}
        )
        return {
            "pipeline": pipeline,
            "tasks": [t.model_dump(mode="json") for t in self.load_tasks(project_id)],
            "mock_mode": config.is_mock_mode(),
            "providers": [p.name for p in config.get_configured_providers()],
            "devops_alerts": list(self.recent_alerts),
            "usage": self.usage_summary(project_id),
            "history_counts": self.history_counts(project_id),
            # Plan §6.4 (AC21): only new keys; everything above is as it was.
            "engine": orchestrator.engine if orchestrator is not None else config.get_pipeline_engine(),
            "task_store": self.task_store,
            "force_mock": config.is_force_mock(),
            "agents": self.roster_views(project_id),
            # Each line with its stations (plan 10.1); ``pipeline.stations`` stays the default line's.
            "pipelines": [
                {**view, "stations": orchestrator.line_stations(view["id"]) if orchestrator is not None else {}}
                for view in self.pipeline_views(project_id)
            ],
            "live": {station: dict(entry) for station, entry in self._live.get(project_id, {}).items()},
            "llm": {"project": settings["llm"], **{k: v for k, v in settings.items() if k != "llm"}},
            "runner": self.runner_status(),
            # Which line each task ran on last, for the counts per line; a project with one line sends
            # its snapshot exactly as before.
            **({"task_lines": dict(self._task_lines.get(project_id, {}))}
               if orchestrator is not None and len(orchestrator.lines) > 1 else {}),
        }

    def usage_summary(self, project_id: str) -> dict:
        """Accumulated-spend summary for a project (task 16)."""

        return {
            "project": self.usage_tracker.project_usage(project_id).to_dict(),
            "daily_cost": self.usage_tracker.daily_cost(),
            "daily_budget_usd": self.usage_tracker.daily_budget_usd,
            "project_budget_usd": self.usage_tracker.project_budget_usd,
            "budget_paused": (
                orchestrator.is_budget_paused()
                if (orchestrator := self.orchestrators.get(project_id)) is not None
                else self.usage_tracker.is_over_budget(project_id)
            ),
        }
