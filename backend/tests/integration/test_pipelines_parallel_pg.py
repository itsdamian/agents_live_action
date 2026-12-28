"""Two lines running at the same time on Postgres (live-action-hud plan 10.2; Task 47).

The runtime as deployed: tasks in Postgres, one ``AsyncPostgresSaver`` shared by every line (plan 10.2
listed its concurrency as to be verified). Two gates wait at once, one on each line, and are answered
one by one, each gate's thread in the saver on its own line; 50 tasks over two lines all finish once
with nothing lost and no thread left in the saver; a line never runs two tasks at once while the two
lines do overlap.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from core.runtime import FactoryRuntime
from models.task import Approval, Priority, Status

pytestmark = pytest.mark.integration
PROJECT = "demo"
FAST = {"id": "fast", "name": "快線", "seats": ["pm", "swe"], "route": {"priority_in": ["critical"]}}


@pytest.fixture
def pg_env(monkeypatch, migrated_db_sqlalchemy_url):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_STEP_DELAY_MS", "5")  # enough for the two lines to overlap
    monkeypatch.setenv("PIPELINE_ENGINE", "langgraph")
    monkeypatch.setenv("TASK_STORE", "db")
    monkeypatch.setenv("PIPELINE_CHECKPOINTER", "postgres")
    monkeypatch.setenv("DATABASE_URL", migrated_db_sqlalchemy_url)
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    monkeypatch.delenv("DAILY_BUDGET_USD", raising=False)
    monkeypatch.delenv("PROJECT_BUDGET_USD", raising=False)


def _runtime(root: Path):
    (root / PROJECT).mkdir(exist_ok=True)
    (root / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
    runtime = FactoryRuntime(projects_dir=root)
    events: list[tuple[str, dict, str | None]] = []

    async def record(project_id, event, data, pipeline_id=None):
        events.append((event, data, pipeline_id))

    runtime.ws_manager.broadcast = record
    return runtime, events


async def _until(predicate, timeout=60.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


def _task_id(data: dict) -> str | None:
    return (data.get("task") or {}).get("id") or data.get("task_id")


def _completed(events, task_id: str) -> bool:
    return any(e == "task:completed" and _task_id(d) == task_id for e, d, _ in events)


async def _status(runtime, task_id: str) -> Status:
    return (await runtime.task_repo.get(PROJECT, task_id)).status


async def _thread_line(runtime, task_id: str) -> str | None:
    """The line the task's thread in the shared saver records; None once the thread is gone.

    A finished task's thread is deleted (a rerun starts afresh, plan D6), so a gate shows its line here
    and a done task shows nothing: no checkpoint is left behind.
    """

    saved = await runtime.checkpointer.aget_tuple({"configurable": {"thread_id": f"{PROJECT}:{task_id}"}})
    return None if saved is None else saved.checkpoint["channel_values"].get("pipeline_id")


async def _threads_left(runtime) -> list[str]:
    left = set()
    async for item in runtime.checkpointer.alist(None):
        left.add(item.config["configurable"]["thread_id"])
    return sorted(left)


def test_two_gates_wait_at_once_and_are_answered_one_by_one(tmp_path: Path, pg_env):
    async def scenario():
        runtime, events = _runtime(tmp_path)
        await runtime.startup()
        try:
            await runtime.wait_ready(PROJECT)
            await runtime.add_pipeline(PROJECT, FAST)
            pipes = runtime.orchestrators[PROJECT]
            on_main = (await runtime.create_task(PROJECT, "main gate", approval=Approval.AFTER_SWE)).id
            on_fast = (await runtime.create_task(PROJECT, "fast gate", approval=Approval.AFTER_SWE,
                                                 pipeline_id="fast")).id
            await _until(lambda: pipes.is_awaiting_approval(on_main) and pipes.is_awaiting_approval(on_fast))
            assert pipes.busy_lines() == {"main": on_main, "fast": on_fast}
            snap = runtime.snapshot(PROJECT)
            assert sorted(g["task"]["id"] for g in snap["pipeline"]["awaiting_approval"]) == sorted([on_main, on_fast])
            assert {p["id"]: p["stations"]["swe"]["status"] for p in snap["pipelines"]} == {
                "main": "awaiting_approval", "fast": "awaiting_approval"}
            # Both gates sit in the shared saver at the same time, each on its own line.
            assert await _thread_line(runtime, on_main) == "main"
            assert await _thread_line(runtime, on_fast) == "fast"

            # fast: rejected, reworked, back at its gate, approved; main keeps waiting meanwhile.
            assert pipes.reject(on_fast, "再改")
            await _until(lambda: sum(e == "task:awaiting_approval" and _task_id(d) == on_fast
                                     for e, d, _ in events) == 2 and pipes.is_awaiting_approval(on_fast))
            assert pipes.approve(on_fast)
            await _until(lambda: _completed(events, on_fast))
            assert pipes.is_awaiting_approval(on_main) and await _status(runtime, on_main) is Status.AWAITING_APPROVAL
            assert pipes.approve(on_main)
            assert pipes.approve(on_main) is False  # answered once
            await _until(lambda: _completed(events, on_main))

            for tid, line in ((on_main, "main"), (on_fast, "fast")):
                assert await _status(runtime, tid) is Status.DONE
                runs = await runtime.run_repo.list_runs(PROJECT, tid)
                assert runs and {r.pipeline_id for r in runs} == {line}
            assert await _threads_left(runtime) == []
            lines = {p for e, d, p in events if _task_id(d) in (on_main, on_fast)}
            assert lines == {"main", "fast"}
            assert {p for e, d, p in events if _task_id(d) == on_fast} == {"fast"}
        finally:
            await runtime.shutdown()

    asyncio.run(scenario())


def _overlaps(events, task_ids: set[str]) -> tuple[dict[str, int], int]:
    """Per line, the most tasks in progress at once; and across lines, the most in progress at once.

    A task is in progress on its line from its first ``station:update`` to its ``task:completed``.
    """

    open_by_line: dict[str, set[str]] = {}
    peak_by_line: dict[str, int] = {}
    peak_all = 0
    for event, data, line in events:
        tid = _task_id(data)
        if tid not in task_ids or line is None:
            continue
        running = open_by_line.setdefault(line, set())
        if event == "station:update" and data.get("status") == "working":
            running.add(tid)
        elif event in ("task:completed", "task:failed"):
            running.discard(tid)
        peak_by_line[line] = max(peak_by_line.get(line, 0), len(running))
        peak_all = max(peak_all, sum(len(s) for s in open_by_line.values()))
    return peak_by_line, peak_all


def test_fifty_tasks_on_two_lines_all_finish_one_at_a_time_per_line(tmp_path: Path, pg_env):
    async def scenario():
        runtime, events = _runtime(tmp_path)
        await runtime.startup()
        try:
            await runtime.wait_ready(PROJECT)
            await runtime.add_pipeline(PROJECT, FAST)
            expected: dict[str, str] = {}
            for i in range(50):
                if i % 4 == 0:  # named
                    t = await runtime.create_task(PROJECT, f"t{i}", pipeline_id="fast")
                elif i % 4 == 1:  # by the rule
                    t = await runtime.create_task(PROJECT, f"t{i}", priority=Priority.CRITICAL)
                else:
                    t = await runtime.create_task(PROJECT, f"t{i}", priority=Priority.LOW)
                expected[t.id] = "fast" if i % 4 in (0, 1) else "main"
            ids = set(expected)
            await _until(lambda: {_task_id(d) for e, d, _ in events if e == "task:completed"} >= ids, timeout=180)
            await asyncio.sleep(0.2)

            # Nothing lost: every task done once, on its line, in the database and in the saver.
            done = [_task_id(d) for e, d, _ in events if e == "task:completed"]
            assert sorted(done) == sorted(ids)  # each exactly once
            assert not [d for e, d, _ in events if e == "task:failed"]
            for tid, line in expected.items():
                assert await _status(runtime, tid) is Status.DONE, tid
                runs = await runtime.run_repo.list_runs(PROJECT, tid)
                assert [(r.pipeline_id, r.outcome) for r in runs] == [(line, "done")], (tid, runs)
                assert {p for e, d, p in events if _task_id(d) == tid} == {line}, tid
            assert await _threads_left(runtime) == []  # every thread of the shared saver closed
            snap = runtime.snapshot(PROJECT)
            assert snap["pipeline"]["done_count"] == 50 and snap["pipeline"]["queue_size"] == 0
            assert runtime.orchestrators[PROJECT].busy_lines() == {}

            # One task at a time on each line; the two lines did run together.
            per_line, together = _overlaps(events, ids)
            assert per_line == {"main": 1, "fast": 1}
            assert together == 2
        finally:
            await runtime.shutdown()

    asyncio.run(scenario())
