"""Session lines in the whole backend: REST, snapshot, restart and what is left behind (specs/claude-session-lines,
Task 17). In-memory repositories and Mock sessions; the runner and the gateway are a stub transport."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

import config
from core.execution.runner_client import FakeRunner
from core.runtime import FactoryRuntime
from core.session.fake import FakeSession
from core.session.orchestrator import count
from core.session.space import Account, Use
from core.session.service import NOT_TAKEN_UP, SessionService
from core.stores import AgentRecord, SessionAgentRecord, SessionRecord
from core.stores.memory import InMemoryNoteRepository, InMemoryRunRepository, InMemorySessionRepository
from core.usage_tracker import UsageTracker
from main import create_app
from models.session_line import DEFAULTS
from models.task import Status
from tests.test_execution_api import (  # noqa: F401  (the env fixture comes with the module)
    PROJECT,
    World,
    _env,
    _project,
    _url,
    go_settings,
    wait_status,
)

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="lines are written only with the graph engine")

AI = {"id": "ai", "name": "AI 線", "mode": "session"}
DESIGNER = {"id": "designer", "display_name": "設計師", "duty": "畫介面", "kind": "make", "look": "beret", "prompt": "你是設計師。"}


class SessionWorld(World):
    def __init__(self):
        super().__init__(FakeRunner(step_delay_ms=0))
        self.sessions, self.notes = InMemorySessionRepository(), InMemoryNoteRepository()

    def app(self, root):
        app = create_app(projects_dir=str(root))
        app.state.runtime = FactoryRuntime(
            projects_dir=root, task_store="db", task_repo=self.tasks, run_repo=self.runs, project_repo=self.projects,
            lineup_repo=self.lineups, checkpointer=self.saver, runner=self.runner, session_repo=self.sessions,
            note_repo=self.notes, session_data=root.parent / f"{root.name}-sessions")
        return app


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setattr("core.session.service.FakeSession", _quick)
    _project(tmp_path)
    return SessionWorld()


def _quick(task, record):
    return FakeSession(task, record, pace=0.3 if "[slow]" in task.title else 0.01)


def _lines(client):
    return {p["id"]: p for p in client.get(_url("/pipelines")).json()["pipelines"]}


def _snapshot(client):
    return client.app.state.runtime.snapshot(PROJECT)


def _task(client, title, line=None):
    r = client.post(_url("/tasks"), json={"title": title, **({"pipeline": line} if line else {})})
    assert r.status_code in (200, 201), r.text
    return r.json()["task"]["id"]


def _until(true):
    end = time.monotonic() + 10
    while not (found := true()):
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)
    return found


def _post(client, path, body=None):
    return client.post(_url(path), content=json.dumps(body or {}), headers={"content-type": "application/json"})


def test_a_session_line_beside_a_line_of_seats(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        before = _snapshot(client)["pipelines"]
        assert set(before[0]) == {"id", "name", "seats", "pending_seats", "is_default", "route", "stations"}
        r = _post(client, "/pipelines", {**AI, "session": {"max_total": 3}})
        assert r.status_code == 201, r.text
        line = r.json()["pipeline"]
        assert (line["mode"], line["seats"], line["running"]) == ("session", ["lead"], None)
        assert line["session"]["max_total"] == 3 and line["session"]["budget_usd"] == 2.0  # the defaults with it
        assert _snapshot(client)["pipelines"][0] == before[0]  # nothing new on the other line

        id = _task(client, "加上登入 [team] [slow]", "ai")
        running = _until(lambda: (now := _lines(client)["ai"]["running"]) and len(now["agents"]) > 1 and now)
        assert running["task_id"] == id and {a["status"] for a in running["agents"]} == {"working"}
        wait_status(client, id, "awaiting_approval")
        running = _lines(client)["ai"]["running"]
        assert running["cost_usd"] > 0 and running["agents"] == []
        assert _post(client, f"/tasks/{id}/approve").status_code == 200
        wait_status(client, id, "done")
        _until(lambda: _lines(client)["ai"]["running"] is None)
        run = client.get(_url(f"/tasks/{id}")).json()["runs"][0]
        assert run["pipeline_id"] == "ai" and [s["id"] for s in run["seats"]] == ["lead"]


def test_two_session_lines_and_the_seats_at_once(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        for id in ("ai", "ai-2"):
            assert _post(client, "/pipelines", {**AI, "id": id}).status_code == 201
        tasks = {line: _task(client, "[team]", line) for line in ("ai", "ai-2", "main")}
        for line in ("ai", "ai-2"):
            wait_status(client, tasks[line], "awaiting_approval")
        wait_status(client, tasks["main"], "done")
        for line in ("ai", "ai-2"):
            assert _lines(client)[line]["running"]["task_id"] == tasks[line]
            _post(client, f"/tasks/{tasks[line]}/approve")
            wait_status(client, tasks[line], "done")
    records = [asyncio.run(world.sessions.latest(PROJECT, tasks[line])) for line in ("ai", "ai-2")]
    assert [r.pipeline_id for r in records] == ["ai", "ai-2"] and records[0].id != records[1].id


def test_stop(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        id = _task(client, "[team] [slow]", "ai")
        _until(lambda: _lines(client)["ai"]["running"])
        assert _post(client, f"/tasks/{id}/stop").json() == {"stopped": id}
        wait_status(client, id, "failed")
        assert _post(client, f"/tasks/{id}/stop").status_code == 409
    assert asyncio.run(world.sessions.latest(PROJECT, id)).status == "stopped"


@pytest.mark.parametrize("body, field", [
    ({"mode": "other"}, "mode"), ({"session": {"budget_usd": 99}}, "session.budget_usd"), ({"seats": ["pm"]}, "seats"),
    ({"session": {"instructions": "\ud800"}}, "session.instructions"),
    ({"mode": "seats", "session": {}, "seats": ["pm", "swe"]}, "session"), ({"mode": "seats"}, "seats"),
])
def test_what_is_refused(world, tmp_path, body, field):
    with TestClient(world.app(tmp_path)) as client:
        r = _post(client, "/pipelines", {**AI, **body})
        assert r.status_code == 422 and field in [e["field"] for e in r.json()["errors"]], r.text
        assert list(_lines(client)) == ["main"]


def test_the_mode_changes_only_while_the_line_is_idle(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        first = _task(client, "[solo]", "ai")
        wait_status(client, first, "awaiting_approval")
        r = client.put(_url("/pipelines/ai"), json={"mode": "seats", "seats": ["pm", "swe"]})
        assert r.status_code == 409 and first in r.json()["detail"]
        # Settings may change: the running task keeps those it began with.
        r = client.put(_url("/pipelines/ai"), json={"session": {"lead_name": "隊長", "max_total": 0}})
        assert (r.status_code, r.json()["effective"]) == (202, "next_task")
        assert r.json()["pipeline"]["session"]["lead_name"] == "隊長"
        _post(client, f"/tasks/{first}/approve")
        wait_status(client, first, "done")
        _until(lambda: _lines(client)["ai"]["running"] is None)
        r = client.put(_url("/pipelines/ai"), json={"mode": "seats"})
        assert r.status_code == 422  # which seats?
        r = _until(lambda: (r := client.put(_url("/pipelines/ai"), json={"mode": "seats", "seats": ["pm", "swe"]})
                            ).status_code == 200 and r)
        assert "mode" not in r.json()["pipeline"] and r.json()["pipeline"]["seats"] == ["pm", "swe"]
        second = _task(client, "seats", "ai")
        wait_status(client, second, "done")
        done = _snapshot(client)["pipeline"]["done_count"]
        assert done == 2
    stored = asyncio.run(world.lineups.get_pipeline(PROJECT, "ai"))
    assert (stored.mode, stored.session, stored.seats) == ("seats", None, ("pm", "swe"))


def test_a_task_that_waits_goes_along_when_the_mode_changes(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        runtime = client.app.state.runtime

        async def go():
            task = await world.tasks.create(PROJECT, "seats", pipeline_id="ai")
            runtime.orchestrators[PROJECT].enqueue(task)  # and before the line can take it:
            await runtime.update_pipeline(PROJECT, "ai", {"mode": "seats", "seats": ["pm", "swe"]})
            return task.id

        wait_status(client, runtime.run_on_loop(go()), "done")


def test_a_session_line_as_the_default(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        assert client.put(_url("/pipelines/main"), json={"mode": "session"}).status_code == 200
        # Agents have no seat there, but the lead may use them.
        r = _post(client, "/agents", DESIGNER)
        assert r.status_code == 201, r.text
        assert _lines(client)["main"]["seats"] == ["lead"]
        assert client.put(_url("/agents/designer"), json={"duty": "畫圖"}).status_code == 200
        assert client.put(_url("/execution"), json=go_settings()).status_code == 200
        assert _post(client, "/pipelines", {"id": "fast", "name": "快線", "seats": ["pm", "swe"]}).status_code == 201
        id = _task(client, "[solo]")
        wait_status(client, id, "awaiting_approval")
        assert client.delete(_url("/agents/designer")).status_code == 200
        assert _snapshot(client)["engine"] == "langgraph"
    # A restart at the gate: the same session, and the line is still one.
    with TestClient(world.app(tmp_path)) as client:
        assert _lines(client)["main"]["mode"] == "session" and list(_lines(client)) == ["main", "fast"]
        assert _until(lambda: _lines(client)["main"]["running"])["cost_usd"] > 0
        assert _post(client, f"/tasks/{id}/approve").status_code == 200
        wait_status(client, id, "done")


def test_a_task_of_the_seats_waits_at_its_gate_over_a_restart_beside_a_session_default(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/pipelines/main"), json={"mode": "session"})
        _post(client, "/pipelines", {"id": "fast", "name": "快線", "seats": ["pm", "swe"]})
        r = _post(client, "/tasks", {"title": "x", "pipeline": "fast", "approval": "after_swe"})
        id = r.json()["task"]["id"]
        wait_status(client, id, "awaiting_approval")
    with TestClient(world.app(tmp_path)) as client:
        assert _post(client, f"/tasks/{id}/approve").status_code == 200
        wait_status(client, id, "done")


def test_lead_is_the_name_of_nobody_else(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        assert _post(client, "/agents", {**DESIGNER, "id": "lead"}).status_code == 422
    # From before the word was reserved.
    asyncio.run(world.lineups.insert_agent(PROJECT, AgentRecord("lead", False, "make", "舊人", "做事", "cap", "x")))
    with TestClient(world.app(tmp_path)) as client:
        r = _post(client, "/pipelines", AI)
        assert r.status_code == 409 and "lead" in r.json()["detail"]
        assert client.put(_url("/pipelines/main"), json={"mode": "session"}).status_code == 409


def test_the_yaml_file_carries_session_lines(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", {**AI, "session": {"max_total": 3}})
        text = client.get(_url("/agents/export")).text
        assert yaml.safe_load(text)["pipelines"][1]["mode"] == "session"
        assert "mode" not in yaml.safe_load(text)["pipelines"][0]

        def put(text):
            r = client.post(_url("/agents/import"), content=text.encode(), headers={"content-type": "application/yaml"})
            assert r.status_code == 200, r.text

        client.delete(_url("/pipelines/ai"))
        put(text)
        assert _lines(client)["ai"]["session"]["max_total"] == 3
        client.put(_url("/pipelines/ai"), json={"mode": "seats", "seats": ["pm", "swe"]})
        put(text)  # switched back
        assert _lines(client)["ai"]["mode"] == "session"
        put(text.replace("max_total: 3", "max_total: 5"))
        assert _lines(client)["ai"]["session"]["max_total"] == 5


@pytest.mark.parametrize("change", ["mode", "remove"])
def test_an_import_while_a_task_is_about_to_begin(world, tmp_path, change):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        runtime, replace_all = client.app.state.runtime, world.lineups.replace_all
        file = yaml.safe_load(client.get(_url("/agents/export")).text)
        ai = file["pipelines"].pop()
        if change == "mode":
            file["pipelines"].append({"id": "ai", "name": ai["name"], "default": False, "seats": ["pm", "swe"]})

        async def slow(*args, **kwargs):
            task = await world.tasks.create(PROJECT, "[solo]", pipeline_id="ai")
            runtime.orchestrators[PROJECT].enqueue(task)
            slow.id = task.id
            await asyncio.sleep(0.2)  # time enough to begin
            await replace_all(*args, **kwargs)

        world.lineups.replace_all = slow
        r = client.post(_url("/agents/import"), content=yaml.safe_dump(file).encode(), headers={"content-type": "application/yaml"})
        assert r.status_code == 200, r.text
        assert "mode" not in _lines(client).get("ai", {})
        wait_status(client, slow.id, "done")


def test_without_the_services_there_is_a_reason(world, tmp_path, monkeypatch):
    with TestClient(world.app(tmp_path)) as client:
        assert client.get("/api/health").json()["sessions"] == {"mode": "fake", "ok": True, "reason": None}
        monkeypatch.setenv("FORCE_MOCK", "false")
        assert client.get("/api/health").json()["sessions"]["mode"] == "off"
        r = _post(client, "/pipelines", AI)
        assert r.status_code == 409 and "compose.runner.yml" in r.json()["detail"]


# -- the runner and the gateway -----------------------------------------------------------------------


@pytest.fixture
def remote(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    secret.write_text("s")
    for name, value in {"FORCE_MOCK": "false", "RUNNER_MODE": "remote", "RUNNER_URL": "http://runner",
                        "GATEWAY_URL": "http://gateway", "RUNNER_TOKEN_FILE": str(secret),
                        "GATEWAY_SECRET_FILE": str(secret)}.items():
        monkeypatch.setenv(name, value)
    there = {"runner": ["old", "live"], "gateway": ["live", "older"], "has_key": True, "asked": [], "active": 0}

    def answer(request):
        if request.method == "DELETE":
            there["asked"].append(f"{request.url.host} {request.url.path}")
            return httpx.Response(204)
        if request.url.path == "/health":
            return httpx.Response(200, json={"has_key": there["has_key"]})
        if request.url.path != "/sessions" and request.url.host == "gateway":
            use = {"input": 100, "output": 10, "cost": 0.3}
            return httpx.Response(200, json={
                "spent_usd": 0.3, "active": there["active"], "by_model": {"claude-sonnet-5-6": use},
                "agents": {"a": {**use, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}}})
        return httpx.Response(200, json=there[request.url.host])

    there["service"] = SessionService(InMemorySessionRepository(), tmp_path, transport=httpx.MockTransport(answer))
    return there


def _record(id, **more):
    return SessionRecord(id, "p", f"task-{id}", "ai", "working", 2.0, created_at=datetime.now(),
                         settings={**DEFAULTS, "model": "claude-sonnet-5-6"}, **more)


def test_what_no_session_needs_any_more_is_removed(remote):
    service = remote["service"]

    async def in_use():
        return {"live"}

    async def go():
        return await service.sweep(in_use, UsageTracker())

    assert asyncio.run(go()) == ["old", "older"]
    assert remote["asked"][:3] == ["gateway /sessions/old/token", "runner /v1/sessions/old", "gateway /sessions/old"]
    assert not any("live" in asked for asked in remote["asked"])


def test_what_a_lost_session_cost_is_counted_before_its_account_goes(remote):
    service, tracker, runs = remote["service"], UsageTracker(), InMemoryRunRepository()

    async def in_use():
        return {"live"}

    async def go():
        run = await runs.open_run("p", "task-older", started_at=datetime.now())
        await service.repo.create(_record("older", run_id=run.id))
        await service.repo.save_agent(SessionAgentRecord("older", "a", "寫後端", "working", datetime.now()))
        await service.close_lost("p", set())
        remote["active"] = 1  # a request has not ended
        await service.sweep(in_use, tracker, runs)
        assert "gateway /sessions/older" not in remote["asked"] and tracker.project_cost("p") == 0
        remote["active"] = 0
        for _ in range(2):  # and never twice
            await service.sweep(in_use, tracker, runs)
        return await service.repo.get("older"), await service.repo.list_agents("older"), await runs.list_runs("p", "task-older")

    record, agents, (run,) = asyncio.run(go())
    agent, lead = sorted(agents, key=lambda a: a.id)
    assert remote["asked"].count("gateway /sessions/older") == 2
    assert tracker.project_cost("p") == record.cost_usd == run.cost_usd == agent.cost_usd == 0.3
    assert (record.status, agent.status, agent.ended_at is not None) == ("failed", "stopped", True)


def test_a_lost_session_and_the_next_one_of_the_same_task_are_counted_apart(remote):
    service, tracker = remote["service"], UsageTracker()

    async def in_use():
        return {"live"}

    async def go():
        await service.repo.create(replace(_record("older"), task_id="t"))
        await service.repo.update("older", status="failed")
        second = replace(_record("live"), task_id="t")
        await service.repo.create(second)

        def account(cost):
            return Account(cost, models={"claude-sonnet-5-6": Use(int(cost * 1000), int(cost * 100), cost)})

        await count(tracker, second, account(0.5))
        await service.sweep(in_use, tracker)
        assert tracker.project_cost("p") == pytest.approx(0.8)
        await count(tracker, second, account(0.6))  # the late record is not taken for its own
        assert tracker.project_cost("p") == pytest.approx(0.9)
        return await service.repo.list_agents("older")

    (lead,) = asyncio.run(go())
    assert lead.id == "lead"


def test_an_approved_task_is_finished_though_the_budget_is_paused(world, tmp_path, monkeypatch):
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        id = _task(client, "[solo]", "ai")
        wait_status(client, id, "awaiting_approval")
        record = client.app.state.runtime.run_on_loop(world.sessions.latest(PROJECT, id))
    # The backend died right after the approval.
    asyncio.run(world.sessions.update(record.id, status="writing"))
    asyncio.run(world.tasks.set_status(PROJECT, id, Status.IN_PROGRESS))
    monkeypatch.setattr("core.project_pipelines.ProjectPipelines.is_budget_paused", lambda self: True)
    with TestClient(world.app(tmp_path)) as client:
        wait_status(client, id, "done")


def test_a_database_that_does_not_answer_removes_nothing(remote):
    async def in_use():
        raise OSError("no database")

    with pytest.raises(OSError):
        asyncio.run(remote["service"].sweep(in_use, UsageTracker()))
    assert remote["asked"] == []


def test_a_session_nobody_takes_up_is_over(remote):
    service = remote["service"]

    async def go():
        for id in ("a", "b"):
            await service.repo.create(_record(id))
        await service.close_lost("p", {"a"})
        return [await service.repo.get(id) for id in ("a", "b")]

    a, b = asyncio.run(go())
    assert a.status == "working" and (b.status, b.error) == ("failed", NOT_TAKEN_UP)


def test_the_gateway_needs_a_key(remote):
    service = remote["service"]
    assert service.status()["ok"] is False  # not looked at yet
    asyncio.run(service.probe())
    assert service.status() == {"mode": "remote", "ok": True, "reason": None}
    remote["has_key"] = False
    asyncio.run(service.probe())
    assert "金鑰" in service.status()["reason"]


# -- approve, reject, abandon, undo (plan S9, S10) -------------------------------------------------
def _at_gate(client, title="[solo]"):
    if "ai" not in _lines(client):
        _post(client, "/pipelines", AI)
    id = _task(client, title, "ai")
    wait_status(client, id, "awaiting_approval")
    return id


def _changes(client, id, **params):
    return client.get(_url(f"/tasks/{id}/changes"), params=params)


def test_changes_are_shown_written_and_undone(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        demo, seen = tmp_path / PROJECT / f"mock-demo/{id}.md", _changes(client, id).json()
        assert (seen["state"], seen["kept"], seen["tests_passed"], seen["budget_usd"]) == ("proposed", True, True, 2.0)
        (file,) = seen["files"]
        assert file["path"] == f"mock-demo/{id}.md" and file["lines"][1] == "+# 示範" and not demo.exists()
        assert _changes(client, id, path=file["path"]).json()["files"] == [file]
        assert _changes(client, id, path="other").status_code == _changes(client, "task-999").status_code == 404
        assert _post(client, f"/tasks/{id}/changes/undo").status_code == 409
        demo.parent.mkdir()
        demo.write_text("mine")
        r = _post(client, f"/tasks/{id}/approve")
        assert r.status_code == 409 and r.json()["conflicts"] == [file["path"]] and demo.read_text() == "mine"
        assert client.get(_url(f"/tasks/{id}")).json()["task"]["status"] == "awaiting_approval"
        demo.unlink()
        assert _post(client, f"/tasks/{id}/approve").json() == {"task_id": id, "decision": "approved"}
        assert "\n".join(x[1:] for x in file["lines"][1:]) + "\n" == demo.read_text()  # just as shown
        wait_status(client, id, "done")
        assert _post(client, f"/tasks/{id}/approve").status_code == 409
        assert _changes(client, id).json()["state"] == "applied"
    with TestClient(world.app(tmp_path)) as client:  # also after a restart
        demo.write_text("later work")
        assert _post(client, f"/tasks/{id}/changes/undo").json()["conflicts"] == [file["path"]]
        demo.write_text("\n".join(x[1:] for x in file["lines"][1:]) + "\n")
        assert _post(client, f"/tasks/{id}/changes/undo").json() == {"task_id": id, "state": "undone", "notes": []}
        assert not demo.exists() and _changes(client, id).json()["state"] == "undone"
        assert _post(client, f"/tasks/{id}/changes/undo").status_code == 409


def test_a_wish_with_a_higher_budget(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        for budget in (1.0, 21, 0):
            assert _post(client, f"/tasks/{id}/reject", {"note": "x", "budget_usd": budget}).status_code == 422
        assert _post(client, f"/tasks/{id}/reject", {"note": "改短", "budget_usd": 3}).status_code == 200
        until = time.monotonic() + 10
        while client.app.state.runtime.run_on_loop(world.sessions.latest(PROJECT, id)).turn < 2 and time.monotonic() < until:
            time.sleep(0.02)
        wait_status(client, id, "awaiting_approval")
        assert _changes(client, id).json()["budget_usd"] == 3
        assert _post(client, f"/tasks/{id}/abandon").json()["decision"] == "abandoned"
        wait_status(client, id, "failed")
        assert _post(client, f"/tasks/{id}/abandon").status_code == 409
        assert _changes(client, id).json()["files"] and not (tmp_path / PROJECT / "mock-demo").exists()


def test_a_write_cut_off_by_the_end_of_the_backend(world, tmp_path, monkeypatch):
    class Killed(BaseException):
        pass

    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        record = client.app.state.runtime.run_on_loop(world.sessions.latest(PROJECT, id))
        store = client.app.state.runtime.sessions.changes

    def step(what):
        if " to mock-demo/" in what:
            raise Killed

    asyncio.run(world.sessions.update(record.id, status="writing"))
    monkeypatch.setattr("core.session.changes._step", step)
    with pytest.raises(Killed):
        store.apply(PROJECT, record.id, tmp_path / PROJECT)
    monkeypatch.setattr("core.session.changes._step", lambda what: None)
    assert list((tmp_path / PROJECT).glob(".ala-write-*"))
    with TestClient(world.app(tmp_path)) as client:
        wait_status(client, id, "awaiting_approval")
        assert not list((tmp_path / PROJECT).glob(".ala-write-*")) and not (tmp_path / PROJECT / "mock-demo").exists()
        assert _post(client, f"/tasks/{id}/approve").status_code == 200
        wait_status(client, id, "done")


# -- the project notes (plan S14, AC14) ------------------------------------------------------------
def _notes(client):
    return client.get(_url("/notes")).json()


def _session(client, world, id):
    return client.app.state.runtime.run_on_loop(world.sessions.latest(PROJECT, id))


def test_a_proposal_counts_only_once_the_user_takes_it(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        first = _at_gate(client, "[team] a")
        (p,) = _notes(client)["proposals"]
        assert (p["action"], p["task_id"], p["stale"]) == ("add", first, False) and _notes(client)["notes"] == []
        _post(client, f"/tasks/{first}/approve")  # without a look at the proposals
        wait_status(client, first, "done")
        assert _notes(client)["notes"] == [] and [x["id"] for x in _notes(client)["proposals"]] == [p["id"]]
        second = _at_gate(client, "[solo] b")
        assert _session(client, world, second).notes == []
        assert client.put(_url(f"/notes/{p['id']}"), json={"accept": True, "text": "用 4 個空格縮排"}).status_code == 200
        assert _session(client, world, second).notes == []  # a task that has begun keeps its notes
        _post(client, "/pipelines", {**AI, "id": "ai2", "name": "AI 線二"})
        third = _task(client, "[solo] c", "ai2")  # another line reads the same ones
        wait_status(client, third, "awaiting_approval")
        assert _session(client, world, third).notes == [{"id": p["id"], "text": "用 4 個空格縮排"}]
    with TestClient(world.app(tmp_path)) as client:
        (note,) = _notes(client)["notes"]
        assert (note["text"], note["task_id"]) == ("用 4 個空格縮排", first) and _notes(client)["proposals"] == []
        assert client.delete(_url(f"/notes/{p['id']}")).json()["notes"] == []
        assert client.delete(_url(f"/notes/{p['id']}")).status_code == 409
        assert client.app.state.runtime.run_on_loop(client.app.state.runtime.notes.for_session("other")) == []


def test_approving_takes_the_changes_and_the_picked_notes_or_neither(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client, "[team] a")
        (p,) = _notes(client)["proposals"]
        demo = tmp_path / PROJECT / f"mock-demo/{id}.md"
        for picks, status in (([{"id": 999}], 409), ([{"id": p["id"], "text": "password: hunter2222"}], 422), ([{"id": p["id"], "text": "x" * 301}], 422)):
            assert _post(client, f"/tasks/{id}/approve", {"notes": picks}).status_code == status and not demo.exists()
        demo.parent.mkdir()
        demo.write_text("mine")
        assert _post(client, f"/tasks/{id}/approve", {"notes": [{"id": p["id"]}]}).json()["conflicts"]
        assert _notes(client)["notes"] == [] and len(_notes(client)["proposals"]) == 1
        demo.unlink()
        assert _post(client, f"/tasks/{id}/approve", {"notes": [{"id": p["id"], "text": "改過的文字"}]}).status_code == 200
        wait_status(client, id, "done")
        assert demo.exists() and [n["text"] for n in _notes(client)["notes"]] == ["改過的文字"] and _notes(client)["proposals"] == []
        undone = _post(client, f"/tasks/{id}/changes/undo").json()
        assert [n["text"] for n in undone["notes"]] == ["改過的文字"] == [n["text"] for n in _notes(client)["notes"]]


def test_notes_by_hand(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _post(client, "/notes", {"text": "  一行\n兩行 "}).json()["id"]
        assert _notes(client)["notes"][0]["text"] == "一行 兩行"
        assert client.put(_url(f"/notes/{id}"), json={"text": "新的"}).json()["notes"][0]["text"] == "新的"
        assert client.put(_url(f"/notes/{id}"), json={"accept": True}).status_code == 409
        assert client.put(_url("/notes/99"), json={"text": "x"}).status_code == 409
        for bad in ("", " \u202e ", "x" * 301, "token=abcdef123456", "\x00"):
            assert _post(client, "/notes", {"text": bad}).status_code == 422, bad


@pytest.mark.parametrize("breaks", ["update", "rewrite"])
@pytest.mark.parametrize("then", ["approve", "abandon"])
def test_an_approval_that_can_not_be_stored_leaves_nothing_in_the_project(world, tmp_path, monkeypatch, breaks, then):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client, "[team] a")
        demo, (p,) = tmp_path / PROJECT / f"mock-demo/{id}.md", _notes(client)["proposals"]
        repo, once = (world.sessions, [1]) if breaks == "update" else (world.notes, [1])
        real = getattr(repo, breaks)

        async def fails(*args, **kwargs):
            if once and (breaks == "rewrite" or (kwargs.get("changes") or {}).get("state") == "applied"):
                once.clear()
                raise OSError("no database")
            return await real(*args, **kwargs)

        monkeypatch.setattr(repo, breaks, fails)
        body = {"notes": [{"id": p["id"]}]}
        assert _post(client, f"/tasks/{id}/approve", body).status_code == 500 and not once
        assert not demo.exists() and _notes(client)["notes"] == [] and _changes(client, id).json()["state"] == "proposed"
        assert _post(client, f"/tasks/{id}/{then}", body).status_code == 200
        wait_status(client, id, "done" if then == "approve" else "failed")
        assert demo.exists() == bool(_notes(client)["notes"]) == (then == "approve")


def test_only_the_changes_that_were_seen_are_approved(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        revision = _changes(client, id).json()["revision"]
        assert _post(client, f"/tasks/{id}/approve", {"revision": "older"}).status_code == 409
        assert client.get(_url(f"/tasks/{id}")).json()["task"]["status"] == "awaiting_approval"
        assert _post(client, f"/tasks/{id}/approve", {"revision": revision}).status_code == 200


def test_an_approval_that_can_not_even_be_taken_back(world, tmp_path, monkeypatch):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        demo, real, once = tmp_path / PROJECT / f"mock-demo/{id}.md", world.sessions.update, [1]

        async def fails(session, **changed):
            if once and (changed.get("changes") or {}).get("state") == "applied":
                once.clear()
                demo.write_text("typed just now")
                raise OSError("no database")
            return await real(session, **changed)

        monkeypatch.setattr(world.sessions, "update", fails)
        r = _post(client, f"/tasks/{id}/approve")
        assert r.status_code == 500 and "已經寫入" in r.json()["detail"] and _changes(client, id).json()["state"] == "applied"
        _post(client, f"/tasks/{id}/abandon")
        wait_status(client, id, "failed")
        assert _post(client, f"/tasks/{id}/changes/undo").status_code == 409 and demo.read_text() == "typed just now"
        demo.write_text("\n".join(x[1:] for x in _changes(client, id).json()["files"][0]["lines"][1:]) + "\n")
        assert _post(client, f"/tasks/{id}/changes/undo").status_code == 200 and not demo.exists()


def test_a_screen_that_connects_in_the_middle_sees_the_task_at_work(world, tmp_path, monkeypatch):
    monkeypatch.setattr("core.session.service.FakeSession", lambda task, record: FakeSession(task, record, pace=0.2))
    with TestClient(world.app(tmp_path)) as client:
        _post(client, "/pipelines", AI)
        id = _task(client, "[solo]", "ai")
        wait_status(client, id, "in_progress")
        time.sleep(0.1)
        (task,) = _snapshot(client)["tasks"]
        assert (task["id"], task["status"]) == (id, "in_progress")


def test_who_did_what_and_what_each_of_them_cost(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        seen = _changes(client, _at_gate(client, "[team]")).json()
    lead, *others = seen["agents"]
    assert (lead["id"], lead["status"]) == ("lead", "done") and lead["summary"]
    assert [a["name"] for a in others] == ["寫後端", "寫前端", "寫測試"] and all(a["summary"] and a["cost_usd"] > 0 for a in others)
    assert round(sum(a["cost_usd"] for a in seen["agents"]), 6) == round(seen["cost_usd"], 6)


def test_old_files_kept_beside_their_place_are_shown_after_a_restart(world, tmp_path):
    with TestClient(world.app(tmp_path)) as client:
        id = _at_gate(client)
        seen = _changes(client, id).json()
        assert seen["beside"] == []
    folder = tmp_path.parent / f"{tmp_path.name}-sessions" / PROJECT / seen["session_id"]
    (folder / "beside.json").write_text('["config.ala-old-1a2b3c", "gone.ala-old-1a2b3c"]')
    kept = tmp_path / PROJECT / "config.ala-old-1a2b3c"
    kept.write_text("old")
    with TestClient(world.app(tmp_path)) as client:
        assert _changes(client, id).json()["beside"] == [kept.name]
        kept.unlink()
        assert _changes(client, id).json()["beside"] == []
