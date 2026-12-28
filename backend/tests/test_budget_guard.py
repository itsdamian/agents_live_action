"""One budget guard per project (live-action-hud plan 10.2, E-g; Task 46).

The lines of a project share its pause: the first line that sees the ceiling crossed pauses the whole
project and is the only one to send the critical alert, even when two lines cross it at once.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

import config
from agents.devops_agent import EVENT_DEVOPS_ALERT
from core.budget_guard import ProjectBudgetGuard
from core.pipeline import PipelineOrchestrator
from core.project_pipelines import ProjectPipelines
from core.usage_tracker import UsageTracker
from models.lineup import BUILTIN_SEATS, DEFAULT_LINEUP, Lineup
from models.task import Priority
from tests.pipeline_harness import make_project, make_task
from tests.test_project_pipelines import _agents

PM, SWE, QA = BUILTIN_SEATS


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")


def over_budget(project_id: str) -> UsageTracker:
    tracker = UsageTracker(project_budget_usd=0.015)
    tracker.record(project_id, "seed", "openai", "gpt-4o", 1000, 1000)  # $0.02 > $0.015
    return tracker


def test_the_guard_pauses_once_and_stays_paused():
    guard = ProjectBudgetGuard()
    assert guard.trip(None, "p") is None
    assert guard.trip(UsageTracker(project_budget_usd=1.0), "p") is None and not guard.paused
    tracker = over_budget("p")
    status = guard.trip(tracker, "p")
    assert status is not None and status.exceeded and guard.paused
    assert guard.trip(tracker, "p") is None  # only the transition is reported
    guard.paused = False  # a reset (as the runtime would after raising the budget)
    assert guard.trip(tracker, "p") is not None


@pytest.mark.skipif(config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine")
def test_two_lines_crossing_the_budget_at_once_send_one_alert(tmp_path):
    first, second = make_task("t-main", priority=Priority.LOW), make_task("t-fast", pipeline_id="fast")
    project = make_project(tmp_path, [first, second])
    tracker = UsageTracker(project_budget_usd=0.015)
    alerts: list[tuple[str, dict]] = []

    def factory(pipeline_id: str) -> PipelineOrchestrator:
        a = _agents()
        return PipelineOrchestrator(
            project.name, project, a["pm"], a["swe"], a["qa"],
            on_event=lambda e, d: alerts.append((pipeline_id, d)) if e == EVENT_DEVOPS_ALERT else None,
            write_deliverables=False, usage_tracker=tracker, engine="langgraph",
            lineup=replace(DEFAULT_LINEUP, pipeline_id=pipeline_id),
        )

    pipes = ProjectPipelines(project.name, factory)
    pipes.adopt_lines([DEFAULT_LINEUP, Lineup("fast", (PM, SWE))], {})
    assert pipes.orchestrator("main").budget_guard is pipes.orchestrator("fast").budget_guard is pipes.budget_guard
    assert not pipes.is_budget_paused()
    # The spend crosses the ceiling while both lines are running a task.
    tracker.record(project.name, "seed", "openai", "gpt-4o", 1000, 1000)

    async def both():
        await asyncio.gather(pipes.orchestrator("main").process_task(first),
                             pipes.orchestrator("fast").process_task(second))

    asyncio.run(both())
    assert len(alerts) == 1 and alerts[0][1]["level"] == "critical" and alerts[0][1]["metric"] == "budget"
    assert pipes.is_budget_paused()
    assert pipes.orchestrator("main").is_budget_paused() and pipes.orchestrator("fast").is_budget_paused()
    assert pipes.snapshot()["budget_paused"] is True
    # Paused for the whole project: no line takes a new task.
    pipes.enqueue(make_task("t-late"))
    pipes.enqueue(make_task("t-late-fast", pipeline_id="fast"))
    assert pipes.queue_size == 0


def test_an_orchestrator_on_its_own_keeps_its_own_guard(tmp_path):
    from tests.pipeline_harness import make_orchestrator

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, _ = make_orchestrator(make_project(tmp_path / "a", []))
    b, _ = make_orchestrator(make_project(tmp_path / "b", []))
    assert a.budget_guard is not b.budget_guard
    a._budget_paused = True  # the old attribute still works (tests and the S11 scenario use it)
    assert a.is_budget_paused() and not b.is_budget_paused()
