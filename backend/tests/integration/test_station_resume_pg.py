"""A task stopped inside SWE goes on from SWE after a restart, on a real PostgreSQL (plan section 12,
phase 2b; Task 53): PM is not run again, no deliverable is written twice, the history stays one run
and the cost has every answer that was recorded.

Each process is its own event loop with its own AsyncPostgresSaver and database connections.
"""

from __future__ import annotations

import asyncio

import psycopg
import pytest

from core.runtime import FactoryRuntime
from core.task_history import NOTE_REDONE
from models.task import Approval, Priority, Status
from tests.integration.test_gate_restart import TASK, _checkpoint_rows, _status, _until, _write_project, pg_env  # noqa: F401
from tests.pipeline_harness import deliverable_names
from tests.test_station_resume import Calls

pytestmark = pytest.mark.integration
LINE = {"id": "fast", "name": "快線", "seats": ["pm", "swe"], "route": {"priority_in": ["critical"]}}


def _runtime(root):
    runtime = FactoryRuntime(projects_dir=root)  # everything from the environment, as in compose
    events: list[tuple[str, dict]] = []

    async def record(project_id, event, data, pipeline_id=None):
        events.append((event, data))

    runtime.ws_manager.broadcast = record
    return runtime, events


@pytest.fixture
def calls(monkeypatch):
    c = Calls(monkeypatch)
    yield c
    c.release.set()


def _finish(root, task=TASK):
    async def process():
        runtime, events = _runtime(root)
        await runtime.startup()
        try:
            async def done():
                return (await runtime.task_repo.get("demo", task)).status is Status.DONE
            await _until(done)
            await asyncio.sleep(0.1)
            runs = await runtime.run_repo.list_runs("demo", task)
            steps = [(s.station, s.status, s.note) for s in await runtime.run_repo.list_steps(runs[0].id)]
        finally:
            await runtime.shutdown()
        return events, runs, steps

    return asyncio.run(process())


def _usage_rows(plain_url, task=TASK) -> int:
    with psycopg.connect(plain_url) as conn:
        return conn.execute("SELECT count(*) FROM usage_records WHERE task_id = %s", (task,)).fetchone()[0]


@pytest.mark.parametrize("moment", ["during the LLM call", "after its files were written"])
def test_swe_interrupted_goes_on_from_swe(tmp_path, pg_env, migrated_db_url, calls, moment):  # noqa: F811
    project = _write_project(tmp_path / "run", "demo", "none")

    async def first_process():
        runtime, _ = _runtime(tmp_path / "run")
        written = asyncio.Event()
        if moment == "during the LLM call":
            calls.hold = ("SWE_agent", 1)
        await runtime.startup()
        if moment != "during the LLM call":
            orch = runtime.orchestrators["demo"].default
            original = orch._persist_deliverable

            async def persist_then_hang(task, station, *args, **kwargs):
                paths = await original(task, station, *args, **kwargs)
                if station == "swe":
                    written.set()
                    await asyncio.Event().wait()
                return paths

            orch._persist_deliverable = persist_then_hang

        async def reached():
            return calls.reached.is_set() or written.is_set()
        await _until(reached)
        assert await _status(runtime, "demo") is Status.IN_PROGRESS
        await runtime.shutdown()
        calls.release.set()

    asyncio.run(first_process())
    calls.hold = None
    events, runs, steps = _finish(tmp_path / "run")

    assert calls.count == {"PM_agent": 1, "SWE_agent": 2, "QA_agent": 1}
    assert "task:created" not in [name for name, _ in events]
    assert [r.outcome for r in runs] == ["done"]
    assert ("swe", "done", NOTE_REDONE) in steps and [s[0] for s in steps].count("pm") == 1
    # A call cut off in the middle reports no usage; one that answered is billed, and so is its repeat.
    recorded = 3 if moment == "during the LLM call" else 4
    assert _usage_rows(migrated_db_url) == recorded
    assert _checkpoint_rows(migrated_db_url, f"demo:{TASK}") == 0

    names = deliverable_names(project, TASK)
    assert len(names) == len(set(names)) and [n for n in names if n.endswith(".md")] == [
        "01_PM_agent.md", "02_SWE_agent.md", "03_QA_agent.md"]


def test_a_task_on_a_second_line_goes_on_on_that_line(tmp_path, pg_env, migrated_db_url, calls):  # noqa: F811
    root = tmp_path / "run"
    (root / "demo").mkdir(parents=True)
    (root / "demo" / "tasks.yaml").write_text("tasks: []\n", encoding="utf-8")
    created = {}

    async def first_process():
        runtime, _ = _runtime(root)
        await runtime.startup()
        await runtime.add_pipeline("demo", LINE)
        calls.hold = ("SWE_agent", 1)
        task = await runtime.create_task("demo", "quick", "", Priority.MEDIUM, Approval.NONE, pipeline_id="fast")
        created["id"] = task.id

        async def reached():
            return calls.reached.is_set()
        await _until(reached)
        await runtime.shutdown()
        calls.release.set()

    asyncio.run(first_process())
    calls.hold = None
    events, runs, _ = _finish(root, created["id"])
    assert calls.count == {"PM_agent": 1, "SWE_agent": 2}  # the fast line has no QA
    assert [(r.pipeline_id, r.outcome) for r in runs] == [("fast", "done")]
