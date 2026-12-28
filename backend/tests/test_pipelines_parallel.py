"""Lines that really run at the same time (live-action-hud plan 10.2; Task 45).

Every line runs on its own agent instances (``BaseAgent`` is not re-entrant), so the run lock of Task 44
is gone: while one line waits at a gate the other goes on, and both lines can wait at their gates at
once and be answered one by one. A change of the project's model rebuilds the agents of every line.
Pending tasks found at startup or added to ``tasks.yaml`` later reach their line through the facade,
and each line's worker re-reads a queued task from the database before it starts it. In-memory
repositories, the Mock LLM, no Docker.
"""

from __future__ import annotations

import asyncio
import time

import pytest
import yaml
from fastapi.testclient import TestClient

import config
from models.task import Approval, Priority, Status
from tests.test_api_pipelines import DESIGNER, FAST, _world
from tests.test_execution_api import PROJECT, _env, _url, wait_status  # noqa: F401

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)


def _pipes(app):
    return app.state.runtime.orchestrators[PROJECT]


def _create(client, **body) -> str:
    r = client.post(_url("/tasks"), json={"title": "t", **body})
    assert r.status_code == 201, r.text
    return r.json()["task"]["id"]


def _history(client) -> dict[str, dict]:
    return {i["task_id"]: i for i in client.get(_url("/history")).json()["items"]}


def test_every_line_runs_on_its_own_agent_instances(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/agents"), json={**DESIGNER, "after": "pm"})
        client.post(_url("/pipelines"), json={"id": "fast", "name": "快線", "seats": ["pm", "designer", "swe"]})
        main, fast = _pipes(app).orchestrator("main"), _pipes(app).orchestrator("fast")
        for seat in ("pm", "designer", "swe"):
            assert main._agents[seat] is not fast._agents[seat], seat
            assert type(main._agents[seat]) is type(fast._agents[seat])
        assert main._agents["designer"] is app.state.runtime._agent_instances[PROJECT]["designer"]
        assert not hasattr(_pipes(app), "_run_lock") or _pipes(app)._run_lock is None


def test_a_line_goes_on_while_another_waits_at_its_gate(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        gated = _create(client, approval="after_swe")
        wait_status(client, gated, "awaiting_approval")
        quick = _create(client, pipeline="fast")
        wait_status(client, quick, "done")  # did not wait for the gate on main
        assert client.get(_url(f"/tasks/{gated}")).json()["task"]["status"] == "awaiting_approval"
        assert client.post(_url(f"/tasks/{gated}/approve")).status_code == 200
        wait_status(client, gated, "done")
        items = _history(client)
        assert (items[gated]["pipeline_id"], items[quick]["pipeline_id"]) == ("main", "fast")


def test_two_lines_wait_at_their_gates_at_once_and_are_answered_one_by_one(tmp_path):
    _, app = _world(tmp_path)
    runtime = app.state.runtime
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        on_main = _create(client, approval="after_swe")
        on_fast = _create(client, approval="after_swe", pipeline="fast")
        wait_status(client, on_main, "awaiting_approval")
        wait_status(client, on_fast, "awaiting_approval")
        snap = runtime.snapshot(PROJECT)
        assert sorted(g["task"]["id"] for g in snap["pipeline"]["awaiting_approval"]) == sorted([on_main, on_fast])
        stations = {p["id"]: p["stations"]["swe"]["status"] for p in snap["pipelines"]}
        assert stations == {"main": "awaiting_approval", "fast": "awaiting_approval"}
        assert _pipes(app).busy_lines() == {"main": on_main, "fast": on_fast}

        assert client.post(_url(f"/tasks/{on_fast}/reject"), json={"note": "再改"}).status_code == 200
        wait_status(client, on_fast, "awaiting_approval")  # reworked, at its gate again
        assert client.post(_url(f"/tasks/{on_fast}/approve")).status_code == 200
        wait_status(client, on_fast, "done")
        assert client.get(_url(f"/tasks/{on_main}")).json()["task"]["status"] == "awaiting_approval"
        assert client.post(_url(f"/tasks/{on_main}/approve")).status_code == 200
        wait_status(client, on_main, "done")


def test_a_new_project_model_rebuilds_the_agents_of_every_line(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        main, fast = _pipes(app).orchestrator("main"), _pipes(app).orchestrator("fast")
        before = (main._agents["swe"], fast._agents["swe"])
        r = client.put(_url("/settings"), json={"llm": "mock"})
        assert r.status_code == 200, r.text
        after = (main._agents["swe"], fast._agents["swe"])
        assert after[0] is not before[0] and after[1] is not before[1] and after[0] is not after[1]


def test_a_task_added_to_tasks_yaml_reaches_its_line(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json={**FAST, "route": {"priority_in": ["critical"]}})
        path = tmp_path / PROJECT / "tasks.yaml"
        entry = {"id": "task-urgent", "title": "urgent", "description": "d", "priority": "critical", "status": "pending"}
        path.write_text(yaml.safe_dump({"tasks": [entry]}, allow_unicode=True), encoding="utf-8")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and "task-urgent" not in _history(client):
            time.sleep(0.05)
        wait_status(client, "task-urgent", "done")
        assert _history(client)["task-urgent"]["pipeline_id"] == "fast"


def test_each_line_re_reads_a_queued_task_before_it_starts(tmp_path):
    _, app = _world(tmp_path)
    runtime = app.state.runtime
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        gated = _create(client, approval="after_swe", pipeline="fast")
        wait_status(client, gated, "awaiting_approval")
        queued = _create(client, pipeline="fast")  # waits behind the gate on fast
        runtime.run_on_loop(runtime.task_repo.set_status(PROJECT, queued, Status.FAILED))
        assert client.post(_url(f"/tasks/{gated}/approve")).status_code == 200
        wait_status(client, gated, "done")
        time.sleep(0.3)
        assert client.get(_url(f"/tasks/{queued}")).json()["task"]["status"] == "failed"  # skipped, not run
        assert queued not in _history(client) or _history(client)[queued]["runs"] == 0


def test_pending_tasks_found_at_startup_go_to_their_lines(tmp_path):
    world, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
    # Two pending tasks stored while nothing runs, one naming fast; then a new process starts.
    runtime = app.state.runtime
    repo = runtime.task_repo
    named = asyncio.run(repo.create(PROJECT, "named", "d", Priority.LOW, Approval.NONE, pipeline_id="fast"))
    plain = asyncio.run(repo.create(PROJECT, "plain", "d", Priority.LOW, Approval.NONE))
    app2 = world.app(tmp_path)
    with TestClient(app2) as client:
        wait_status(client, named.id, "done")
        wait_status(client, plain.id, "done")
        items = _history(client)
        assert (items[named.id]["pipeline_id"], items[plain.id]["pipeline_id"]) == ("fast", "main")
