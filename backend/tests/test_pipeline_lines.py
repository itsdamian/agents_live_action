"""Several lines in one project, one task at a time (live-action-hud plan 10.1, 10.2a E-a, E-f; Task 42).

The orchestrator picks each task's line when the task starts (its own ``pipeline_id``, else the first
matching rule, else the default), runs it on that line's graph (compiled once per seat signature),
keeps each line's stations apart, and names the line of every event (the envelope's ``pipeline_id``)
once the project has more than one line. An agent seated on a line with an execution station and on
one without gets the prompt of the task's line (AC-MP2). A task stopped at its gate comes back on its
own line after a restart. The runtime loads every stored line, shows each with its stations in the
snapshot, records the line of each run, and a held task (``AUTO_START_TASKS=off``) starts on its line.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.memory import InMemorySaver

import config
from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import FakeRunner
from core.llm_client import MockLLMClient
from core.runtime import FactoryRuntime
from core.stores import PipelineRecord
from core.stores.memory import (
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from models.lineup import BUILTIN_SEATS, Lineup, Seat
from models.task import Approval, Priority, Status
from tests.pipeline_harness import make_orchestrator, make_project, make_task

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)

PM, SWE, QA = BUILTIN_SEATS
MAIN = Lineup("main", (PM, SWE, QA))
FAST = Lineup("fast", (PM, SWE))
GO_RUN = Seat("go-run", "run", False, "Go 執行", "跑 Go", "visor")
EXEC = Lineup("exec", (PM, SWE, GO_RUN, QA))
IDLE = {"status": "idle", "task_id": None, "task_title": None}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
    monkeypatch.delenv("MOCK_RUN_FAIL_FIRST", raising=False)


async def _until(predicate, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


class Recording(MockLLMClient):
    """The Mock, recording every (prompt, system prompt)."""

    def __init__(self, role: str, name: str) -> None:
        super().__init__(role=role, name=name)
        self.calls: list[tuple[str, str | None]] = []

    def call(self, prompt: str, system_prompt: str | None = None) -> str:
        self.calls.append((prompt, system_prompt))
        return super().call(prompt, system_prompt)


def lines(project: Path, *lineups: Lineup, routes=None, agents=None, swe_client=None, saver=None):
    """An orchestrator on ``lineups`` (the first is the default); every event with its line."""

    orch, _ = make_orchestrator(project, engine="langgraph", swe_client=swe_client)
    if saver is not None:
        orch.use_checkpointer(saver)
    seen: list[tuple[str, dict, str | None]] = []
    orch._on_event = orch._on_live_event = lambda e, d: seen.append((e, d, orch.event_pipeline_id(e, d)))
    orch.adopt_lines(lineups, agents or {}, routes=routes)
    return orch, seen


def task_of(data: dict) -> str | None:
    return (data.get("task") or {}).get("id") or data.get("task_id")


# -- choosing and running ----------------------------------------------------------------------------


def test_tasks_on_two_lines_run_one_at_a_time_each_on_its_own_line(tmp_path, caplog):
    tasks = [
        make_task("t-high", title="high one", priority=Priority.HIGH),
        make_task("t-med", title="medium one", priority=Priority.MEDIUM),
        make_task("t-crit", title="critical one", priority=Priority.CRITICAL),
        make_task("t-named", title="named one", priority=Priority.LOW, pipeline_id="fast"),
        make_task("t-gone", title="lost one", priority=Priority.LOW, pipeline_id="gone"),
    ]
    expected = {"t-high": "fast", "t-crit": "fast", "t-named": "fast", "t-med": "main", "t-gone": "main"}
    orch, seen = lines(make_project(tmp_path, tasks), MAIN, FAST,
                       routes={"fast": {"priority_in": ["critical", "high"]}})

    async def scenario():
        for task in tasks:
            orch.enqueue(task)
        orch.start()
        # The status is stored before task:completed goes out: wait for the events themselves.
        await _until(lambda: sum(e == "task:completed" for e, _, _ in seen) == len(tasks))
        await orch.stop()

    with caplog.at_level(logging.WARNING, logger="core.pipeline"):
        asyncio.run(scenario())

    # Every event of a task names the task's line, the live phases too.
    labelled = [(task_of(d), pid) for _, d, pid in seen if task_of(d)]
    assert labelled and all(pid == expected[tid] for tid, pid in labelled)
    phases = {(task_of(d), d["station"]) for e, d, _ in seen if e == "agent:phase"}
    assert {s for t, s in phases if expected[t] == "fast"} == {"pm", "swe"}
    assert {s for t, s in phases if expected[t] == "main"} == {"pm", "swe", "qa"}
    # One task at a time for the whole project: each task ends before the next starts.
    starts_and_ends = [(e, task_of(d)) for e, d, _ in seen if e in ("task:created", "task:completed")]
    assert [e for e, _ in starts_and_ends] == ["task:created", "task:completed"] * 5
    assert [t for e, t in starts_and_ends[::2]] == ["t-crit", "t-high", "t-med", "t-named", "t-gone"]
    # The line a task names but that is gone: the default, with a warning.
    assert any("gone" in r.getMessage() and "main" in r.getMessage() for r in caplog.records)
    # Each line keeps its own stations; one compiled graph per line shape; nothing in flight now.
    assert orch.line_stations("fast") == {"pm": IDLE, "swe": IDLE}
    assert orch.station_states == {"pm": IDLE, "swe": IDLE, "qa": IDLE}
    assert len(orch._graph_runner._graphs) == 2
    assert orch.current_pipeline_id is None


def test_a_project_with_one_line_names_no_line(tmp_path):
    task = make_task()
    orch, seen = lines(make_project(tmp_path, [task]), MAIN)
    asyncio.run(orch.process_task(task))
    assert task.status is Status.DONE
    assert seen and all(pid is None for _, _, pid in seen)
    assert orch.line_for(task) == ("main", None)


def test_a_line_shown_while_its_task_works(tmp_path):
    task = make_task(pipeline_id="fast")
    orch, _ = lines(make_project(tmp_path, [task]), MAIN, FAST)
    shown = []
    orch._on_event = lambda e, d: shown.append((e, orch.line_stations("fast"), orch.line_stations("main")))
    asyncio.run(orch.process_task(task))
    working = [(fast, main) for e, fast, main in shown if e == "station:update" and "working" in str(fast)]
    assert working and all(main == {"pm": IDLE, "swe": IDLE, "qa": IDLE} for _, main in working)
    assert not orch.is_working()


def test_a_lineup_change_names_its_line_and_an_unknown_line_is_refused(tmp_path):
    orch, seen = lines(make_project(tmp_path, []), MAIN, FAST)

    async def scenario():
        assert await orch.request_lineup(Lineup("fast", (PM, SWE, QA)), {}) == "now"
        with pytest.raises(ValueError):
            await orch.request_lineup(Lineup("other", (PM, SWE)), {})

    asyncio.run(scenario())
    assert [(e, pid) for e, _, pid in seen] == [("agent:joined", "fast"), ("pipeline:updated", "fast")]
    assert orch.line("fast").ids == ("pm", "swe", "qa") and orch.lineup == MAIN


# -- AC-MP2: the same SWE on a line with an execution station and on one without -------------------------


def test_swe_on_a_line_without_the_execution_station_gets_exactly_the_old_prompt(tmp_path):
    go = make_task("t-go", title="write go code")
    plain = make_task("t-plain", title="plain task")
    project = make_project(tmp_path, [go, plain])
    runner = FakeRunner(fail_first=False, step_delay_ms=0)
    run_agent = RunAgent("go-run", templates.get_template("go").model_copy(update={"enabled": True}),
                         runner, projects_dir=project)
    swe = Recording("Software Engineer", "SWE_agent")
    orch, seen = lines(project, MAIN, EXEC, routes={"exec": {"title_regex": r"\bgo\b"}},
                       agents={"go-run": run_agent}, swe_client=swe)

    asyncio.run(orch.process_task(go))
    assert go.status is Status.DONE and len(runner.created) == 1
    assert orch._agents["swe"].execution_mode == ("manifest", "go")
    on_exec = list(swe.calls)
    assert "FILE_MANIFEST" in (on_exec[0][1] or "")  # told about the execution station there

    asyncio.run(orch.process_task(plain))
    assert plain.status is Status.DONE and len(runner.created) == 1  # no sandbox for the plain line
    assert orch._agents["swe"].execution_mode is None
    on_main = swe.calls[len(on_exec):]

    # The same task on a project that never had an execution station.
    fresh_swe = Recording("Software Engineer", "SWE_agent")
    (tmp_path / "fresh").mkdir()
    fresh, _ = make_orchestrator(make_project(tmp_path / "fresh", [make_task("t-plain", title="plain task")]),
                                 engine="langgraph", swe_client=fresh_swe)
    asyncio.run(fresh.process_task(make_task("t-plain", title="plain task")))
    assert on_main == fresh_swe.calls
    assert all("FILE_MANIFEST" not in (system or "") for _, system in on_main)
    assert {pid for e, d, pid in seen if task_of(d) == "t-go"} == {"exec"}
    assert {pid for e, d, pid in seen if task_of(d) == "t-plain"} == {"main"}


# -- a gate on another line survives a restart -------------------------------------------------------------


def test_a_task_waiting_at_its_gate_on_another_line_comes_back_on_that_line(tmp_path):
    task = make_task("t-gate", approval=Approval.AFTER_SWE, pipeline_id="fast")
    project = make_project(tmp_path, [task])
    saver = InMemorySaver()
    first, before = lines(project, MAIN, FAST, saver=saver)

    async def until_the_gate():
        run = asyncio.ensure_future(first.process_task(task))
        await _until(lambda: first.is_awaiting_approval(task.id))
        assert first.line_stations("fast")["swe"]["status"] == "awaiting_approval"
        assert first.station_states["swe"] == IDLE
        run.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await run

    asyncio.run(until_the_gate())
    assert {pid for e, _, pid in before if e == "task:awaiting_approval"} == {"fast"}

    # The line is gone after the restart: nothing to resume.
    without, _ = lines(project, MAIN, Lineup("other", (PM, SWE)), saver=saver)
    assert asyncio.run(without.restore_gate(task)) is False

    second, after = lines(project, MAIN, FAST, saver=saver)

    async def resume():
        assert await second.restore_gate(task)
        assert second.line_stations("fast")["swe"]["status"] == "awaiting_approval"
        assert second.station_states["swe"] == IDLE
        second.start()
        assert second.approve(task.id)
        await _until(lambda: any(e == "task:completed" for e, _, _ in after))
        await second.stop()

    asyncio.run(resume())
    assert after and {pid for _, d, pid in after if task_of(d)} == {"fast"}
    assert [e for e, _, _ in after if e.startswith("task:")] == ["task:approved", "task:completed"]


# -- the runtime ---------------------------------------------------------------------------------------------

PROJECT = "demo"


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tasks = InMemoryTaskRepository()
        self.runs = InMemoryRunRepository()
        self.projects = InMemoryProjectRepository(self.tasks, self.runs)
        self.lineups = InMemoryLineupRepository(self.projects)

    def runtime(self):
        runtime = FactoryRuntime(projects_dir=self.root, task_store="db", task_repo=self.tasks,
                                 run_repo=self.runs, project_repo=self.projects, lineup_repo=self.lineups,
                                 checkpointer=InMemorySaver())
        sent: list[tuple[str, dict, str | None]] = []

        async def record(project_id, event, data, pipeline_id=None):
            sent.append((event, data, pipeline_id))

        runtime.ws_manager.broadcast = record
        return runtime, sent


def test_the_runtime_loads_every_line_and_runs_each_task_on_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    for name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "RUNNER_MODE"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / PROJECT).mkdir()
    (tmp_path / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
    world = World(tmp_path)

    async def scenario():
        runtime, _ = world.runtime()
        await runtime.startup()
        await runtime.wait_ready(PROJECT)
        await runtime.shutdown()
        await world.lineups.save_pipeline(
            PROJECT, PipelineRecord("fast", "快線", False, ("pm", "swe"), route={"priority_in": ["high"]}))
        held = await world.tasks.create(PROJECT, "named", "d", Priority.LOW, Approval.NONE, pipeline_id="fast")

        runtime, sent = world.runtime()
        await runtime.startup()
        await runtime.wait_ready(PROJECT)
        try:
            snap = runtime.snapshot(PROJECT)
            assert runtime.is_startable(PROJECT, held.id)  # held back, not run yet
            await runtime.start_task(PROJECT, held.id)
            await _until(lambda: runtime.load_tasks(PROJECT)[0].status is Status.DONE)
            urgent = await runtime.create_task(PROJECT, "urgent", "d", Priority.HIGH)
            plain = await runtime.create_task(PROJECT, "plain", "d", Priority.MEDIUM)
            await _until(lambda: all(t.status is Status.DONE for t in runtime.load_tasks(PROJECT)))
            runs = {t: await world.runs.list_runs(PROJECT, t) for t in (held.id, urgent.id, plain.id)}
        finally:
            await runtime.shutdown()
        return snap, sent, runs, {held.id: "fast", urgent.id: "fast", plain.id: "main"}

    snap, sent, runs, expected = asyncio.run(scenario())

    assert [(v["id"], v["name"], v["seats"]) for v in snap["pipelines"]] == [
        ("main", "主線", ["pm", "swe", "qa"]), ("fast", "快線", ["pm", "swe"])]
    assert snap["pipelines"][1]["stations"] == {"pm": IDLE, "swe": IDLE}
    assert snap["pipeline"]["stations"] == {"pm": IDLE, "swe": IDLE, "qa": IDLE}
    labelled = [(task_of(d), pid) for _, d, pid in sent if task_of(d) in expected]
    assert labelled and all(pid == expected[tid] for tid, pid in labelled)
    for task_id, line in expected.items():
        (run,) = runs[task_id]
        assert run.pipeline_id == line
        assert [s["id"] for s in run.seats] == (["pm", "swe"] if line == "fast" else ["pm", "swe", "qa"])


def test_the_event_bus_passes_the_line_only_when_there_is_one():
    from core.event_bus import InProcessEventBus

    bus, got = InProcessEventBus(), []

    async def old_style(project_id, event, data):  # a subscriber written before several lines
        got.append(("old", event))

    async def new_style(project_id, event, data, pipeline_id=None):
        got.append(("new", event, pipeline_id))

    bus.subscribe(new_style)

    async def scenario():
        await bus.publish("p", "a", {}, "fast")
        bus.subscribe(old_style)
        await bus.publish("p", "b", {})

    asyncio.run(scenario())
    assert got == [("new", "a", "fast"), ("new", "b", None), ("old", "b")]
