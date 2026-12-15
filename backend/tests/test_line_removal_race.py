"""Removing a line while a task for it arrives (QA gate H, F1).

The runtime used to delete the line's row first and stop the running line after an await: a task its
worker picked up in between (taken, not yet in flight) started on the line, stopping it then failed,
the API answered 500, and the row was gone while the line kept running with a task at its gate. Now
the running line goes first (its busy check and its removal with no await in between): either the
task keeps it busy (409, nothing deleted) or the task is handed to the default line and the row goes.
Either way the stored lines and the running ones agree, and the task ends at its gate on a line that
exists. Also: a task enqueued on the loop is in its line's queue at once, so a line removed right
after still finds it and hands it on.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

import config
from core.runtime import LineupRequestError
from models.task import Approval, Priority
from tests.pipeline_harness import make_project, make_task
from tests.test_api_pipelines import FAST as FAST_BODY
from tests.test_api_pipelines import _world
from tests.test_execution_api import PROJECT, _env, _url, wait_status  # noqa: F401  (the env fixture comes with the module)
from tests.test_project_pipelines import facade

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)


@pytest.mark.parametrize("db_delay", [0.0, 0.01, 0.05])
def test_a_line_removed_while_a_task_for_it_arrives_stays_consistent(tmp_path, db_delay):
    world, app = _world(tmp_path)
    original = world.lineups.delete_pipeline

    async def slow_delete(project_id, pipeline_id):
        await asyncio.sleep(db_delay)  # a real database takes a while
        return await original(project_id, pipeline_id)

    world.lineups.delete_pipeline = slow_delete
    with TestClient(app) as client:
        runtime = app.state.runtime
        assert client.post(_url("/pipelines"), json=FAST_BODY).status_code == 201

        async def both():
            create = runtime.create_task(PROJECT, "race", "", Priority.MEDIUM, Approval.AFTER_SWE, pipeline_id="fast")
            remove = runtime.remove_pipeline(PROJECT, "fast")
            return await asyncio.gather(create, remove, return_exceptions=True)

        task, removed = runtime.run_on_loop(both())
        assert not isinstance(task, BaseException), task
        # Never a 500: either the line went, or the task kept it busy (409).
        assert removed is None or (isinstance(removed, LineupRequestError) and removed.status == 409), removed

        stored = {p.id for p in runtime.run_on_loop(world.lineups.list_pipelines(PROJECT))}
        running = {p["id"] for p in client.get(_url("/pipelines")).json()["pipelines"]}
        assert stored == running == ({"main"} if removed is None else {"main", "fast"})

        wait_status(client, task.id, "awaiting_approval")
        ran_on = client.get(_url(f"/tasks/{task.id}")).json()["runs"][0]["pipeline_id"]
        assert ran_on in running
        assert client.post(_url(f"/tasks/{task.id}/approve")).status_code == 200
        wait_status(client, task.id, "done")


def test_a_task_enqueued_just_before_its_line_is_removed_runs_on_the_default_line(tmp_path):
    task = make_task("t-fast", pipeline_id="fast")
    pipes, seen = facade(make_project(tmp_path, [task]))

    async def scenario():
        pipes.start()
        pipes.enqueue(task)
        await pipes.remove_line("fast")  # no await in between: the task must already be in fast's queue
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while not any(e == "task:completed" for e, _, _ in seen):
            assert loop.time() < deadline, "the task never ran (left in the removed line's queue)"
            await asyncio.sleep(0.01)
        await pipes.stop()

    asyncio.run(scenario())
    assert [line for e, _, line in seen if e == "task:completed"] == ["main"]
