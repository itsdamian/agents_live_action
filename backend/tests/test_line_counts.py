"""The snapshot says on which line each task ran last (``task_lines``), so the HUD can count done and
failed tasks per line. Only a project with several lines sends it; it is the same after a restart.
"""

from __future__ import annotations

import asyncio

import pytest
import yaml

import config
from core.stores import PipelineRecord
from models.task import Priority, Status
from tests.test_pipeline_lines import PROJECT, World, _until

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)


def test_the_snapshot_names_the_line_each_task_ran_on(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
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
        first = await runtime.create_task(PROJECT, "first", "d", Priority.HIGH)
        await _until(lambda: runtime.load_tasks(PROJECT)[0].status is Status.DONE)
        one_line = runtime.snapshot(PROJECT)
        await runtime.shutdown()
        await world.lineups.save_pipeline(
            PROJECT, PipelineRecord("fast", "快線", False, ("pm", "swe"), route={"priority_in": ["high"]}))

        runtime, _ = world.runtime()
        await runtime.startup()
        await runtime.wait_ready(PROJECT)
        urgent = await runtime.create_task(PROJECT, "urgent", "d", Priority.HIGH)
        plain = await runtime.create_task(PROJECT, "plain", "d", Priority.MEDIUM)
        await _until(lambda: all(t.status is Status.DONE for t in runtime.load_tasks(PROJECT)))
        live = runtime.snapshot(PROJECT)
        await runtime.shutdown()

        runtime, _ = world.runtime()
        await runtime.startup()
        await runtime.wait_ready(PROJECT)
        restarted = runtime.snapshot(PROJECT)
        await runtime.rerun_task(PROJECT, first.id)  # it ran on main; its priority now picks the fast line
        await _until(lambda: runtime.snapshot(PROJECT)["task_lines"][first.id] == "fast")
        await _until(lambda: all(t.status is Status.DONE for t in runtime.load_tasks(PROJECT)))
        await runtime.shutdown()
        return one_line, live, restarted, {first.id: "main", urgent.id: "fast", plain.id: "main"}

    one_line, live, restarted, expected = asyncio.run(scenario())

    assert "task_lines" not in one_line
    assert live["task_lines"] == expected
    assert restarted["task_lines"] == expected
