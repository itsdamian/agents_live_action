"""A gate on a line other than the default survives a restart on Postgres (live-action-hud plan 10.1;
Task 42, QA gate G). The checkpoint keeps the task's line: after the restart the snapshot shows the gate
on that floor, every event names that line, the gate is not announced again, and the run is recorded on it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from core.runtime import FactoryRuntime
from models.task import Status

pytestmark = pytest.mark.integration
TASK = "task-g"


@pytest.fixture
def pg_env(monkeypatch, migrated_db_sqlalchemy_url):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
    monkeypatch.setenv("PIPELINE_ENGINE", "langgraph")
    monkeypatch.setenv("TASK_STORE", "db")
    monkeypatch.setenv("PIPELINE_CHECKPOINTER", "postgres")
    monkeypatch.setenv("DATABASE_URL", migrated_db_sqlalchemy_url)
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    monkeypatch.delenv("DAILY_BUDGET_USD", raising=False)
    monkeypatch.delenv("PROJECT_BUDGET_USD", raising=False)


def _runtime(root):
    runtime = FactoryRuntime(projects_dir=root)
    events: list[tuple[str, dict, str | None]] = []

    async def record(project_id, event, data, pipeline_id=None):
        events.append((event, data, pipeline_id))

    runtime.ws_manager.broadcast = record
    return runtime, events


async def _until(predicate, timeout=30.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not await predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_gate_on_another_line_comes_back_on_it_after_a_restart(tmp_path: Path, pg_env, decision):
    project = tmp_path / "demo"
    project.mkdir()
    entry = {"id": TASK, "title": "Gate me", "description": "d", "priority": "high", "status": "pending",
             "approval": "after_swe"}
    (project / "tasks.yaml").write_text(yaml.safe_dump({"tasks": [entry]}), encoding="utf-8")
    out: dict = {}

    async def before():
        runtime, events = _runtime(tmp_path)
        await runtime.startup()
        await runtime.wait_ready("demo")
        await runtime.add_pipeline("demo", {"id": "fast", "name": "快線", "seats": ["pm", "swe"],
                                            "route": {"priority_in": ["high"]}})
        await runtime.start_task("demo", TASK)
        orch = runtime.orchestrators["demo"]

        async def at_gate():
            return orch.is_awaiting_approval(TASK) and any(e == "task:awaiting_approval" for e, _, _ in events)

        await _until(at_gate)
        out["first"] = {p for e, _, p in events if e == "task:awaiting_approval"}
        await runtime.shutdown()

    async def after():
        runtime, events = _runtime(tmp_path)
        await runtime.startup()
        await runtime.wait_ready("demo")
        try:
            snap = runtime.snapshot("demo")
            out["fast"] = {k: v["status"] for k, v in next(p for p in snap["pipelines"] if p["id"] == "fast")["stations"].items()}
            out["default"] = {k: v["status"] for k, v in snap["pipeline"]["stations"].items()}
            orch = runtime.orchestrators["demo"]

            async def waiting():
                return orch.is_awaiting_approval(TASK)

            await _until(waiting)
            assert (orch.approve(TASK) if decision == "approve" else orch.reject(TASK, "fix it"))
            assert orch.approve(TASK) is False  # the gate was answered once
            if decision == "reject":
                await _until(waiting)
                assert orch.approve(TASK)

            async def done():
                return (await runtime.task_repo.get("demo", TASK)).status is Status.DONE

            await _until(done)
            await _until(lambda: asyncio.sleep(0, any(e == "task:completed" for e, _, _ in events)))
            out["runs"] = [(r.pipeline_id, [s["id"] for s in r.seats]) for r in await runtime.run_repo.list_runs("demo", TASK)]
        finally:
            await runtime.shutdown()
        out["after"] = [(e, p) for e, _, p in events if e.startswith("task:") or e in ("station:update", "agent:phase")]

    asyncio.run(before())
    asyncio.run(after())
    assert out["first"] == {"fast"}
    assert out["fast"]["swe"] == "awaiting_approval" and out["default"]["swe"] == "idle"
    assert out["after"] and {p for _, p in out["after"]} == {"fast"}
    names = [e for e, _ in out["after"] if e.startswith("task:")]
    assert "task:completed" in names
    assert names.count("task:awaiting_approval") == (1 if decision == "reject" else 0)  # not announced again
    assert out["runs"] and all(run == ("fast", ["pm", "swe"]) for run in out["runs"])
