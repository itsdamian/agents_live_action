"""AUTO_START_TASKS: pending tasks found on disk wait to be started when it is off (DB mode).

In-memory repositories, the Mock LLM, no Docker. The default (on) is the old behaviour: a project
dropped into ``projects/`` runs its pending tasks at once.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

import config
from core.runtime import FactoryRuntime
from core.stores.memory import (
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app

PROJECT = "demo"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
    monkeypatch.setenv("PIPELINE_ENGINE", "langgraph")
    for name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "AUTO_START_TASKS", "RUNNER_MODE"):
        monkeypatch.delenv(name, raising=False)


def _project(root: Path, tasks: list[dict]) -> None:
    (root / PROJECT).mkdir(parents=True, exist_ok=True)
    (root / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": tasks}, sort_keys=False), encoding="utf-8")


def _task(task_id: str, priority: str = "medium") -> dict:
    return {"id": task_id, "title": f"title {task_id}", "description": "d", "priority": priority, "status": "pending"}


class World:
    """What outlives a restart: the repositories."""

    def __init__(self) -> None:
        self.tasks = InMemoryTaskRepository()
        self.runs = InMemoryRunRepository()
        self.projects = InMemoryProjectRepository(self.tasks, self.runs)
        self.lineups = InMemoryLineupRepository(self.projects)

    def client(self, root: Path) -> TestClient:
        app = create_app(projects_dir=str(root))
        app.state.runtime = FactoryRuntime(
            projects_dir=root, task_store="db", task_repo=self.tasks, run_repo=self.runs,
            project_repo=self.projects, lineup_repo=self.lineups,
        )
        return TestClient(app)


def _url(path: str = "") -> str:
    return f"/api/projects/{PROJECT}{path}"


def _status(client, task_id: str) -> str:
    return client.get(_url(f"/tasks/{task_id}")).json()["task"]["status"]


def _wait(client, task_id: str, status: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    seen = None
    while time.monotonic() < deadline:
        seen = _status(client, task_id)
        if seen == status:
            return
        time.sleep(0.05)
    raise AssertionError(f"{task_id} never became {status}; is {seen}")


def _stays(client, task_id: str, status: str, seconds: float = 1.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        assert _status(client, task_id) == status
        time.sleep(0.1)


def test_default_is_on():
    assert config.is_auto_start_tasks() is True


@pytest.mark.parametrize("value,expected", [("", True), ("true", True), ("1", True), ("garbage", True),
                                           ("false", False), ("0", False), ("No", False), (" OFF ", False)])
def test_flag_parsing(monkeypatch, value, expected):
    monkeypatch.setenv("AUTO_START_TASKS", value)
    assert config.is_auto_start_tasks() is expected


def test_on_runs_pending_tasks_at_once_as_before(tmp_path):
    _project(tmp_path, [_task("task-001")])
    with World().client(tmp_path) as client:
        _wait(client, "task-001", "done")
        assert client.get(_url("/tasks/task-001")).json()["startable"] is False


def test_off_holds_pending_tasks_until_started(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    _project(tmp_path, [_task("task-001"), _task("task-002", "high")])
    with World().client(tmp_path) as client:
        _stays(client, "task-001", "pending")
        assert _status(client, "task-002") == "pending"
        detail = client.get(_url("/tasks/task-001")).json()
        assert detail["startable"] is True and detail["runs"] == []

        r = client.post(_url("/tasks/task-001/start"))
        assert r.status_code == 202 and r.json()["task"]["id"] == "task-001"
        _wait(client, "task-001", "done")
        assert _status(client, "task-002") == "pending"  # the other one still waits
        assert client.get(_url("/tasks/task-001")).json()["startable"] is False


def test_start_twice_or_unknown_or_not_held(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    _project(tmp_path, [_task("task-001")])
    with World().client(tmp_path) as client:
        assert client.post(_url("/tasks/task-001/start")).status_code == 202
        again = client.post(_url("/tasks/task-001/start"))
        assert again.status_code == 409 and "task-001" in again.json()["detail"]
        assert client.post(_url("/tasks/task-404/start")).status_code == 404
        assert client.post("/api/projects/nope/tasks/task-001/start").status_code == 404
        _wait(client, "task-001", "done")
        assert client.post(_url("/tasks/task-001/start")).status_code == 409  # finished: use rerun


def test_start_is_refused_when_auto_start_is_on(tmp_path):
    _project(tmp_path, [_task("task-001")])
    with World().client(tmp_path) as client:
        _wait(client, "task-001", "done")
        assert client.post(_url("/tasks/task-001/start")).status_code == 409


def test_tasks_created_from_the_api_always_start_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    _project(tmp_path, [_task("task-001")])
    with World().client(tmp_path) as client:
        made = client.post(_url("/tasks"), json={"title": "from the UI"}).json()["task"]["id"]
        _wait(client, made, "done")
        _stays(client, "task-001", "pending", 0.5)


def test_a_restart_holds_the_still_pending_tasks_again(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    _project(tmp_path, [_task("task-001")])
    world = World()
    with world.client(tmp_path) as first:
        _stays(first, "task-001", "pending", 0.5)
    with world.client(tmp_path) as second:  # same repositories, a new process
        _stays(second, "task-001", "pending", 0.5)
        assert second.get(_url("/tasks/task-001")).json()["startable"] is True
        assert second.post(_url("/tasks/task-001/start")).status_code == 202
        _wait(second, "task-001", "done")


def test_a_task_added_to_tasks_yaml_later_is_held_too(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_START_TASKS", "false")
    _project(tmp_path, [_task("task-001")])
    with World().client(tmp_path) as client:
        _stays(client, "task-001", "pending", 0.3)
        _project(tmp_path, [_task("task-001"), _task("task-002")])  # the watcher imports the new entry
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if client.get(_url("/tasks/task-002")).status_code == 200:
                break
            time.sleep(0.2)
        else:
            pytest.fail("the watcher never imported task-002")
        _stays(client, "task-002", "pending", 0.5)
        assert client.get(_url("/tasks/task-002")).json()["startable"] is True
