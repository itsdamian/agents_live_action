"""``DELETE /tasks/{id}``: a task that has not started can be cancelled (plan section 17, O2)."""

from __future__ import annotations

import asyncio
import threading

import pytest

from core.stores.memory import InMemoryProjectRepository, InMemoryRunRepository, InMemoryTaskRepository
from models.task import Status
from tests.stores.contract_cancel import CancelContract
from tests.test_auto_start_tasks import PROJECT, World, _env, _project, _status, _stays, _task, _url, _wait  # noqa: F401


class TestInMemoryCancel(CancelContract):
    @pytest.fixture
    def repos(self):
        tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
        return InMemoryProjectRepository(tasks, runs), tasks, runs


@pytest.fixture
def held(monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")


def _cancel(client, task_id):
    return client.delete(_url(f"/tasks/{task_id}"))


def _create(client, title, **extra):
    return client.post(_url("/tasks"), json={"title": title, "approval": "none", **extra}).json()["task"]["id"]


def _blocked(client):
    """A task stopped at its gate: whatever comes after it stays in the queue."""

    first = _create(client, "first", approval="after_swe")
    _wait(client, first, "awaiting_approval")
    return first


def test_a_queued_task_is_gone_and_never_runs(tmp_path):
    _project(tmp_path, [])
    with World().client(tmp_path) as client:
        first = _blocked(client)
        second, third = _create(client, "second"), _create(client, "third")
        orchestrator = client.app.state.runtime.orchestrators[PROJECT]
        assert orchestrator.queue_size == 2
        with client.websocket_connect(f"/ws/{PROJECT}") as ws:
            assert ws.receive_json()["event"] == "snapshot"
            response = _cancel(client, second)
            assert (response.status_code, response.json()) == (200, {"task": None})
            message = ws.receive_json()
        assert message["event"] == "task:cancelled"
        assert message["data"] == {"task_id": second, "task": None, "queue_size": 1, "history_counts": {
            "pending": 1, "in_progress": 0, "awaiting_approval": 1, "done": 0, "failed": 0}}
        assert client.get(_url(f"/tasks/{second}")).status_code == 404
        assert _cancel(client, second).status_code == 404
        client.post(_url(f"/tasks/{first}/approve"))
        _wait(client, third, "done")
        assert client.app.state.runtime.orchestrators[PROJECT].queue_size == 0


def test_a_new_task_may_get_the_id_and_runs_once_as_itself(tmp_path):
    _project(tmp_path, [])
    world = World()
    with world.client(tmp_path) as client:
        first = _blocked(client)
        old = _create(client, "old", priority="critical")
        assert _cancel(client, old).status_code == 200
        new = _create(client, "new", priority="low")
        assert new == old and client.app.state.runtime.orchestrators[PROJECT].queue_size == 1
        client.post(_url(f"/tasks/{first}/approve"))
        _wait(client, new, "done")
        detail = client.get(_url(f"/tasks/{new}")).json()
        assert detail["task"]["title"] == "new" and len(detail["runs"]) == 1


def test_a_started_or_finished_task_is_refused(tmp_path):
    _project(tmp_path, [])
    with World().client(tmp_path) as client:
        first = _blocked(client)
        assert _cancel(client, first).status_code == 409
        client.post(_url(f"/tasks/{first}/approve"))
        _wait(client, first, "done")
        assert _cancel(client, first).status_code == 409
        assert _cancel(client, "task-404").status_code == 404
        assert client.delete("/api/projects/nope/tasks/task-001").status_code == 404


def test_calling_off_a_rerun_keeps_the_history(tmp_path):
    _project(tmp_path, [])
    with World().client(tmp_path) as client:
        done = _create(client, "ran before")
        _wait(client, done, "done")
        _blocked(client)
        assert client.post(_url(f"/tasks/{done}/rerun")).status_code == 202
        assert _status(client, done) == "pending"
        assert _cancel(client, done).json()["task"]["status"] == "done"
        detail = client.get(_url(f"/tasks/{done}")).json()
        assert detail["task"]["status"] == "done" and len(detail["runs"]) == 1
        assert client.app.state.runtime.orchestrators[PROJECT].queue_size == 0


def test_an_entry_of_tasks_yaml_does_not_come_back_until_it_changes(tmp_path, held):
    _project(tmp_path, [_task("task-001"), _task("task-002")])
    world = World()
    with world.client(tmp_path) as client:
        _stays(client, "task-001", "pending", 0.2)
        assert _cancel(client, "task-001").status_code == 200
        assert client.post(_url("/tasks/task-001/start")).status_code == 404
    with world.client(tmp_path) as client:  # a restart reads the file again
        _stays(client, "task-002", "pending", 0.2)
        assert client.get(_url("/tasks/task-001")).status_code == 404
    _project(tmp_path, [_task("task-001", "high"), _task("task-002")])
    with world.client(tmp_path) as client:
        _stays(client, "task-001", "pending", 0.2)


def test_file_mode_says_why_not(tmp_path):
    from fastapi.testclient import TestClient

    from main import create_app

    _project(tmp_path, [])
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        response = _cancel(client, "task-001")
        assert response.status_code == 409 and "TASK_STORE=db" in response.json()["detail"]


@pytest.mark.parametrize("cancel_first", [True, False])
def test_the_worker_and_a_cancel_never_both_get_the_task(tmp_path, held, cancel_first):
    """The worker takes the task while it is being cancelled, or the other way round."""

    _project(tmp_path, [_task("task-001")])
    world = World()
    with world.client(tmp_path) as client:
        _stays(client, "task-001", "pending", 0.2)
        runtime = client.app.state.runtime
        slow = "cancel_pending" if cancel_first else "get"
        original, reached, calls = getattr(world.tasks, slow), threading.Event(), []

        async def slowly(*args, **kwargs):
            result = None if cancel_first else await original(*args, **kwargs)
            calls.append(slow)
            if len(calls) == 1:
                reached.set()
                await asyncio.sleep(0.3)
            return await original(*args, **kwargs) if cancel_first else result

        async def race():
            orchestrator = runtime.orchestrators[PROJECT]
            task = await world.tasks.get(PROJECT, "task-001")
            setattr(world.tasks, slow, slowly)
            if cancel_first:
                cancelling = asyncio.ensure_future(runtime.cancel_task(PROJECT, "task-001"))
                await asyncio.sleep(0.05)
                orchestrator.enqueue(task)
            else:
                orchestrator.enqueue(task)
                await asyncio.sleep(0.05)
                cancelling = asyncio.ensure_future(runtime.cancel_task(PROJECT, "task-001"))
            return (await asyncio.gather(cancelling, return_exceptions=True))[0]

        outcome = runtime.run_on_loop(race())
        assert reached.is_set()
        if cancel_first:
            assert outcome is None
            _create(client, "after")  # gets the same id; the worker is alive and runs only this one
            _wait(client, "task-001", "done")
            assert [r["outcome"] for r in client.get(_url("/tasks/task-001")).json()["runs"]] == ["done"]
        else:
            assert isinstance(outcome, ValueError)
            _wait(client, "task-001", "done")


def test_cancelling_works_on_every_line(tmp_path, held):
    """The facade closes every line's queue; statuses stay right."""

    _project(tmp_path, [_task("task-001")])
    world = World()
    with world.client(tmp_path) as client:
        _stays(client, "task-001", "pending", 0.2)
        added = client.post(_url("/pipelines"), json={"id": "fast", "name": "快線", "seats": ["swe"]})
        assert added.status_code == 201, added.text
        assert _cancel(client, "task-001").status_code == 200
        made = _create(client, "on the other line", pipeline="fast")
        _wait(client, made, Status.DONE.value)
