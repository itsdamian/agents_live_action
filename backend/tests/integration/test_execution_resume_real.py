"""The backend is killed while a sandbox runs, with checkpoints in PostgreSQL: the task goes on from the
execution station in a new sandbox (real runner, real database, real SIGKILL).

``test_execution_restart_real.py`` is the same with checkpoints in memory, where nothing is left to go on
from. The runner has one place here and the old sandbox would keep it for over a minute, so finishing in
time also shows that the old sandbox was removed.
"""

from __future__ import annotations

import time

import pytest

from tests.integration import test_execution_restart_real as restart
from tests.integration.test_execution_restart_real import _running, _sandboxes, _until, world  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.execution]


@pytest.fixture(autouse=True)
def resumable(monkeypatch):
    proc = restart.Proc

    def start(args, cwd, env):
        return proc(args, cwd, {**env, "PIPELINE_CHECKPOINTER": "postgres"} if "main:app" in args else env)

    monkeypatch.setattr(restart, "Proc", start)
    monkeypatch.setattr(restart, "SLEEP", ["sleep", "6"])
    monkeypatch.setattr(restart, "TOTAL_TIMEOUT_S", 60)
    monkeypatch.setenv("RUNNER_MAX_WORKSPACES", "1")


def _finished(world, task_id):  # noqa: F811
    detail = _until(lambda: (d := world.task(task_id))["task"]["status"] in ("done", "failed") and d, 45, "the task to finish")
    assert detail["task"]["status"] == "done", detail["runs"][0]
    run, = detail["runs"]
    steps = [(s["station"], s["note"]) for s in run["steps"] if s["station"]]
    assert [s for s, _ in steps] == ["pm", "swe", "runner", "qa"]  # PM and SWE did not work twice
    assert [s for s, note in steps if note] == ["runner"]
    assert [e["passed"] for e in run["executions"]] == [True]
    _until(lambda: not _sandboxes(), 15, "no sandbox left behind")


def test_the_backend_is_killed_while_the_sandbox_runs(world):  # noqa: F811
    task_id = world.dispatch("restart while running")
    old = _until(_running, 60, "the sandbox to start")[0].id
    time.sleep(1)
    world.backend.kill()
    world.start_backend()
    new = _until(lambda: [c.id for c in _running() if c.id != old], 30, "a new sandbox")
    assert len(new) == 1 and old not in [c.id for c in _sandboxes()]
    _finished(world, task_id)


def test_both_are_killed_and_the_runner_comes_back_later(world):  # noqa: F811
    task_id = world.dispatch("restart of everything")
    _until(_running, 60, "the sandbox to start")
    world.backend.kill()
    world.runner.kill()
    world.start_backend()
    time.sleep(4)
    assert world.task(task_id)["task"]["status"] == "in_progress"
    world.start_runner()
    _finished(world, task_id)
