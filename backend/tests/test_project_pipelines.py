"""ProjectPipelines: one orchestrator per line behind the old interface (live-action-hud plan 10.2; Task 44).

``enqueue`` puts a task on its line's own queue; ``approve`` / ``reject`` find the line holding the
gate; the snapshot is the default line's with every line's queue, gates and counters; removing a line
hands its queued tasks to the line they now choose. Until each line has its own agents (Task 45) the
lines share a run lock: one task at a time for the project; without it two lines really run together.
A task waiting at its gate on another line comes back on that line after a restart.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import config
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.swe_agent import SWEAgent
from core.llm_client import MockLLMClient
from core.pipeline import PipelineOrchestrator
from core.project_pipelines import ProjectPipelines
from models.lineup import BUILTIN_SEATS, DEFAULT_LINEUP, Lineup
from models.task import Approval, Priority, Status
from tests.pipeline_harness import _make_config, make_project, make_task

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)

PM, SWE, QA = BUILTIN_SEATS
FAST = Lineup("fast", (PM, SWE))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")


async def _until(predicate, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def _agents():
    return {
        "pm": PMAgent(_make_config("PM_agent", "Project Manager"),
                      llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0),
        "swe": SWEAgent(_make_config("SWE_agent", "Software Engineer"),
                        llm_client=MockLLMClient(role="Software Engineer", name="SWE_agent"), retry_wait_multiplier=0),
        "qa": QAAgent(_make_config("QA_agent", "Quality Assurance"),
                      llm_client=MockLLMClient(role="Quality Assurance", name="QA_agent"), retry_wait_multiplier=0),
    }


def facade(project, *, serial=True, saver=None, routes=None):
    """A ProjectPipelines on main + fast; every event with the line whose orchestrator sent it."""

    seen: list[tuple[str, dict, str]] = []

    def factory(pipeline_id: str) -> PipelineOrchestrator:
        # Each line its own agents here (so the parallel case is safe without Task 45).
        a = _agents()
        return PipelineOrchestrator(
            project.name, project, a["pm"], a["swe"], a["qa"],
            on_event=lambda e, d: seen.append((e, d, pipeline_id)),
            on_live_event=lambda e, d: seen.append((e, d, pipeline_id)),
            write_status=True, write_deliverables=False, engine="langgraph",
            lineup=replace(DEFAULT_LINEUP, pipeline_id=pipeline_id),
        )

    pipes = ProjectPipelines(project.name, factory, serial=serial)
    if saver is not None:
        pipes.use_checkpointer(saver)
    pipes.adopt_lines([DEFAULT_LINEUP, FAST], {}, routes=routes or {"fast": {"priority_in": ["critical"]}})
    return pipes, seen


def task_of(d: dict) -> str | None:
    return (d.get("task") or {}).get("id") or d.get("task_id")


def test_each_line_has_its_own_orchestrator_and_queue(tmp_path):
    tasks = [make_task("t-high", priority=Priority.CRITICAL), make_task("t-med"),
             make_task("t-named", pipeline_id="fast"), make_task("t-gone", pipeline_id="gone")]
    pipes, _ = facade(make_project(tmp_path, tasks))
    assert [l.pipeline_id for l in pipes.lines] == ["main", "fast"]
    assert pipes.orchestrator("fast") is not pipes.orchestrator("main")
    for t in tasks:
        pipes.enqueue(t)
    assert (pipes.orchestrator("main").queue_size, pipes.orchestrator("fast").queue_size) == (2, 2)
    assert pipes.queue_size == 4
    snap = pipes.snapshot()
    assert snap["queue_size"] == 4 and set(snap["stations"]) == {"pm", "swe", "qa"}


def test_an_orchestrator_built_for_another_line_is_refused(tmp_path):
    project = make_project(tmp_path, [])
    a = _agents()

    def factory(pipeline_id: str) -> PipelineOrchestrator:
        # Always the default line, whatever line was asked for.
        return PipelineOrchestrator(project.name, project, a["pm"], a["swe"], a["qa"],
                                    write_deliverables=False, engine="langgraph", lineup=DEFAULT_LINEUP)

    pipes = ProjectPipelines(project.name, factory)  # main for main is fine
    with pytest.raises(ValueError, match="'fast' was built for 'main'"):
        pipes.adopt_lines([DEFAULT_LINEUP, FAST], {}, routes={"fast": {"priority_in": ["critical"]}})


def test_tasks_run_on_their_lines_and_the_gate_is_answered_where_it_waits(tmp_path):
    gated = make_task("t-gate", approval=Approval.AFTER_SWE, pipeline_id="fast")
    plain = make_task("t-plain")
    pipes, seen = facade(make_project(tmp_path, [gated, plain]))

    async def scenario():
        pipes.start()
        pipes.enqueue(gated)
        await _until(lambda: pipes.is_awaiting_approval("t-gate"))
        assert pipes.busy_lines() == {"fast": "t-gate"}
        snap = pipes.snapshot()
        assert [g["task"]["id"] for g in snap["awaiting_approval"]] == ["t-gate"]
        assert pipes.line_stations("fast")["swe"]["status"] == "awaiting_approval"
        assert snap["stations"]["swe"]["status"] == "idle"  # the default line's stations
        assert pipes.reject("nope") is False
        assert pipes.approve("t-gate") is True
        pipes.enqueue(plain)
        await _until(lambda: sum(e == "task:completed" for e, _, _ in seen) == 2)
        await pipes.stop()

    asyncio.run(scenario())
    assert {line for _, d, line in seen if task_of(d) == "t-gate"} == {"fast"}
    assert {line for _, d, line in seen if task_of(d) == "t-plain"} == {"main"}
    assert pipes.done_count == 2 and pipes.snapshot()["done_count"] == 2
    pipes.done_count = 7  # the runtime sets the database's count
    assert pipes.done_count == 7


@pytest.mark.parametrize("serial", [True, False])
def test_a_gate_on_one_line_holds_the_other_only_while_the_lines_share_their_agents(tmp_path, serial):
    gated = make_task("t-gate", approval=Approval.AFTER_SWE)  # main
    quick = make_task("t-quick", pipeline_id="fast")
    pipes, seen = facade(make_project(tmp_path, [gated, quick]), serial=serial)
    done = lambda tid: any(e == "task:completed" and task_of(d) == tid for e, d, _ in seen)  # noqa: E731

    async def scenario():
        pipes.start()
        pipes.enqueue(gated)
        await _until(lambda: pipes.is_awaiting_approval("t-gate"))
        pipes.enqueue(quick)
        if serial:
            await asyncio.sleep(0.3)
            assert not done("t-quick")  # one task at a time for the project
            assert quick.status is Status.PENDING
        else:
            await _until(lambda: done("t-quick"))  # the other line went on
            assert pipes.is_awaiting_approval("t-gate")
        pipes.approve("t-gate")
        await _until(lambda: done("t-gate") and done("t-quick"))
        await pipes.stop()

    asyncio.run(scenario())
    order = [task_of(d) for e, d, _ in seen if e == "task:completed"]
    assert order == (["t-gate", "t-quick"] if serial else ["t-quick", "t-gate"])


def test_removing_a_line_hands_its_waiting_tasks_to_the_default_line(tmp_path):
    gated = make_task("t-gate", approval=Approval.AFTER_SWE)
    taken = make_task("t-taken", pipeline_id="fast")
    queued = make_task("t-queued", pipeline_id="fast")
    pipes, seen = facade(make_project(tmp_path, [gated, taken, queued]))

    async def scenario():
        pipes.start()
        pipes.enqueue(gated)
        await _until(lambda: pipes.is_awaiting_approval("t-gate"))
        pipes.enqueue(taken)
        fast = pipes.orchestrator("fast")
        await _until(lambda: fast.taken is not None)  # its worker took it and waits for the run lock
        pipes.enqueue(queued)
        await asyncio.sleep(0.01)  # enqueue on a running loop is a call_soon
        assert fast.queue_size == 1 and "fast" not in pipes.busy_lines()
        with pytest.raises(ValueError):
            await pipes.remove_line("main")
        await pipes.remove_line("fast")
        assert [l.pipeline_id for l in pipes.lines] == ["main"]
        await asyncio.sleep(0.01)
        assert pipes.orchestrator("main").queue_size == 2  # neither task is lost
        pipes.approve("t-gate")
        await _until(lambda: sum(e == "task:completed" for e, _, _ in seen) == 3)
        await pipes.stop()

    asyncio.run(scenario())
    assert ("pipeline:removed", {"pipeline_id": "fast"}, "fast") in seen
    finished = {task_of(d): line for e, d, line in seen if e == "task:completed"}
    assert finished == {"t-gate": "main", "t-taken": "main", "t-queued": "main"}


def test_a_gate_on_another_line_is_restored_on_it(tmp_path):
    task = make_task("t-gate", approval=Approval.AFTER_SWE, pipeline_id="fast")
    project = make_project(tmp_path, [task])
    saver = InMemorySaver()
    first, _ = facade(project, saver=saver)

    async def until_the_gate():
        run = asyncio.ensure_future(first.orchestrator("fast").process_task(task))
        await _until(lambda: first.is_awaiting_approval("t-gate"))
        run.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await run

    asyncio.run(until_the_gate())
    second, seen = facade(project, saver=saver)

    async def resume():
        assert await second.restore_gate(task)
        assert second.orchestrator("fast").is_awaiting_approval("t-gate")
        assert not second.orchestrator("main").is_awaiting_approval("t-gate")
        second.start()
        assert second.approve("t-gate")
        await _until(lambda: any(e == "task:completed" for e, _, _ in seen))
        await second.stop()

    asyncio.run(resume())
    assert {line for _, d, line in seen if task_of(d)} == {"fast"}
