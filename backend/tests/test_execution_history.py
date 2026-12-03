"""Execution history: run:executed -> task_run_executions, the task detail and the note wall
(execution-station Task 16), with the in-memory repositories and a FakeRunner pipeline."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import FakeRunner
from core.history_view import LiveState, build_history, task_runs_view
from core.stores.memory import InMemoryRunRepository, InMemoryTaskRepository
from core.task_history import HistoryRecorder, TrackerUsage
from core.usage_tracker import UsageTracker
from models.lineup import BUILTIN_SEATS, Lineup, Seat
from tests.hud_harness import make_orchestrator_with_repo
from tests.pipeline_harness import ScriptedClient, make_project, make_task
from tests.test_history_api import PROJECT as API_PROJECT
from tests.test_history_api import _db_app, _project, _wait_status

PM, SWE, QA = BUILTIN_SEATS
RUN = Seat("runner", "run", False, "執行", "在沙盒執行建置與測試", "visor")
LINEUP = Lineup("main", (PM, SWE, RUN, QA))
PROJECT = "demo-project"
GOOD = "```go path=main.go\npackage main\n```\n```go path=go.mod\nmodule x\n```\n"


@pytest.fixture(autouse=True)
def _mock_only(monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")


def seats_snapshot(_project_id):
    return [s.snapshot() for s in LINEUP.seats]


def run_pipeline(tmp_path, runs, runner):
    task = make_task()
    project = make_project(tmp_path, [task])
    recorder = HistoryRecorder(runs, usage=TrackerUsage(UsageTracker()), seats=seats_snapshot)
    orch, events = make_orchestrator_with_repo(
        project, engine="langgraph", task_repo=InMemoryTaskRepository(),
        swe_client=ScriptedClient("Software Engineer", "SWE_agent", [GOOD, GOOD]),
    )
    asyncio.run(orch._task_repo.insert_if_absent(PROJECT, task, source="yaml"))
    orch._agents["runner"] = RunAgent("runner", templates.get_template("go").model_copy(update={"enabled": True}),
                                      runner, projects_dir=project)
    orch._graph_runner.use_lineup(LINEUP)

    async def forward(event, data):
        events.append((event, data))
        await recorder.handle(PROJECT, event, data)

    orch._on_event = forward
    done = asyncio.run(orch.process_task(task))
    return done, project, events


def test_executions_are_recorded_and_match_the_deliverable(tmp_path):
    runs = InMemoryRunRepository()
    runner = FakeRunner(fail_first=True, step_delay_ms=0)
    task, project, events = run_pipeline(tmp_path, runs, runner)
    assert task.status.value == "done" and task.rework_count == 1

    run = asyncio.run(runs.list_runs(PROJECT, "task-001"))[0]
    executions = asyncio.run(runs.list_executions(run.id))
    assert [(e.station, e.seq, e.passed) for e in executions] == [("runner", 1, False), ("runner", 2, True)]

    # the stored commands are the event's, and carry no output text
    emitted = [d for e, d in events if e == "run:executed"]
    assert [x.commands for x in executions] == [d["commands"] for d in emitted]
    assert all("output" not in c for e in executions for c in e.commands)
    assert executions[0].commands[0]["exit_code"] == 1 and executions[1].commands[0]["exit_code"] == 0

    # each report path exists and its command table agrees with the stored result
    for e in executions:
        report = (project / e.report_path).read_text()
        assert re.search(r"\| `gofmt -l \.` \| 必要 \| " + ("通過" if e.passed else r"失敗（結束碼 1）"), report)
        assert e.report_path.endswith("_runner_report.md")
    assert executions[0].report_path != executions[1].report_path


def test_task_runs_view_and_history_carry_executions(tmp_path):
    runs = InMemoryRunRepository()
    task, project, _ = run_pipeline(tmp_path, runs, FakeRunner(fail_first=True, step_delay_ms=0))
    view = asyncio.run(task_runs_view(runs, PROJECT, "task-001"))
    ex = view[0]["executions"]
    assert [(e["station"], e["seq"], e["passed"]) for e in ex] == [("runner", 1, False), ("runner", 2, True)]
    assert ex[0]["report_path"].startswith("deliverables/task-001/") and ex[0]["commands"][0]["argv"] == ["gofmt", "-l", "."]

    body = asyncio.run(build_history([task], project_id=PROJECT, run_repo=runs, project_path=project,
                                     live=LiveState(), current_seats=seats_snapshot(PROJECT)))
    assert body["items"][0]["run_passed"] is True


def test_run_passed_reflects_the_latest_execution_and_is_null_without_one(tmp_path):
    runs = InMemoryRunRepository()
    task = make_task()
    project = make_project(tmp_path, [task])

    async def scenario():
        run = await runs.open_run(PROJECT, task.id, started_at=task.created_at)
        def item():
            return build_history([task], project_id=PROJECT, run_repo=runs, project_path=project,
                                 live=LiveState(), current_seats=[])
        assert (await item())["items"][0]["run_passed"] is None
        await runs.add_execution(run.id, station="runner", passed=True, commands=[], report_path=None, at=task.created_at)
        await runs.add_execution(run.id, station="runner", passed=False, commands=[], report_path=None, at=task.created_at)
        assert (await item())["items"][0]["run_passed"] is False

    asyncio.run(scenario())


def test_recorder_ignores_a_failed_write(tmp_path, caplog):
    class Broken(InMemoryRunRepository):
        async def add_execution(self, *a, **k):
            raise RuntimeError("db down")

    runs = Broken()
    task, _, _ = run_pipeline(tmp_path, runs, FakeRunner(fail_first=False, step_delay_ms=0))
    assert task.status.value == "done"  # recording never breaks the pipeline


def test_reading_executions_after_a_new_repository_view(tmp_path):
    # Executions live in the repository, not in the recorder: a second recorder (a restart) still reads them.
    runs = InMemoryRunRepository()
    run_pipeline(tmp_path, runs, FakeRunner(fail_first=False, step_delay_ms=0))
    fresh = asyncio.run(task_runs_view(runs, PROJECT, "task-001"))
    assert [e["passed"] for e in fresh[0]["executions"]] == [True]


def test_api_task_detail_lists_executions_with_a_report_url(tmp_path):
    _project(tmp_path)
    tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
    with TestClient(_db_app(tmp_path, tasks, runs)) as client:
        client.post(f"/api/projects/{API_PROJECT}/tasks", json={"title": "one"})
        _wait_status(client, "task-001", "done")
        run = asyncio.run(runs.list_runs(API_PROJECT, "task-001"))[0]
        asyncio.run(runs.add_execution(
            run.id, station="runner", passed=False, commands=[{"argv": ["go", "test"], "exit_code": 1}],
            report_path="deliverables/task-001/04_runner_report.md", at=run.started_at))
        asyncio.run(runs.add_execution(run.id, station="runner", passed=True, commands=[], report_path=None, at=run.started_at))
        detail = client.get(f"/api/projects/{API_PROJECT}/tasks/task-001").json()
    ex = detail["runs"][0]["executions"]
    assert [(e["seq"], e["passed"]) for e in ex] == [(1, False), (2, True)]
    assert ex[0]["report_url"] == f"/api/projects/{API_PROJECT}/tasks/task-001/deliverables/04_runner_report.md"
    assert ex[1]["report_url"] is None


def test_agent_outputs_show_the_run_seats_report(tmp_path):
    from core.deliverables import read_agent_outputs

    d = tmp_path / "deliverables" / "t1"
    d.mkdir(parents=True)
    (d / "01_runner_report.md").write_text("old")
    (d / "03_runner_report.md").write_text("# 執行報告")
    seats = [{"id": "runner", "display_name": "執行", "kind": "run"}]
    out = read_agent_outputs(tmp_path, "t1", seats)
    assert [(o["station"], o["content"]) for o in out] == [("runner", "# 執行報告")]
    # a non-run seat with that id does not pick it up
    assert read_agent_outputs(tmp_path, "t1", [{"id": "runner", "kind": "make"}]) == []
