"""Execution station REST + runtime (execution-station Task 18), in-memory stores and a FakeRunner."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

import config
from core.execution import templates
from core.execution.runner_client import FakeRunner, RemoteRunner
from core.runtime import FactoryRuntime
from core.stores.memory import (
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app

PROJECT = "demo"
pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="the execution endpoints write only with the graph engine"
)
RUN_AGENT = {"display_name": "執行", "duty": "在沙盒執行建置與測試", "kind": "run", "look": "visor",
             "id": "runner", "after": "swe"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
    for name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "RUNNER_MODE",
                 "MOCK_RUN_FAIL_FIRST", "RUNNER_IMAGE_ALLOWLIST"):
        monkeypatch.delenv(name, raising=False)


def _project(root: Path, files: dict[str, str] | None = None) -> Path:
    project = root / PROJECT
    project.mkdir(parents=True, exist_ok=True)
    (project / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}, sort_keys=False), encoding="utf-8")
    for name, text in (files or {}).items():
        (project / name).write_text(text, encoding="utf-8")
    return project


class World:
    def __init__(self, runner=None) -> None:
        self.tasks = InMemoryTaskRepository()
        self.runs = InMemoryRunRepository()
        self.projects = InMemoryProjectRepository(self.tasks, self.runs)
        self.lineups = InMemoryLineupRepository(self.projects)
        self.saver = InMemorySaver()
        self.runner = runner

    def app(self, root: Path):
        app = create_app(projects_dir=str(root))
        app.state.runtime = FactoryRuntime(
            projects_dir=root, task_store="db", task_repo=self.tasks, run_repo=self.runs,
            project_repo=self.projects, lineup_repo=self.lineups, checkpointer=self.saver, runner=self.runner)
        return app

    def settings(self):
        return asyncio.run(self.projects.get_settings(PROJECT))


def _url(path: str = "") -> str:
    return f"/api/projects/{PROJECT}{path}"


def go_settings(**over) -> dict:
    return {**templates.get_template("go").model_dump(), "enabled": True, **over}


def fake_world(tmp_path, **kw):
    _project(tmp_path)
    return World(FakeRunner(step_delay_ms=0, **kw))


def wait_status(client, task_id, target, timeout=30):
    deadline = time.monotonic() + timeout
    seen = None
    while time.monotonic() < deadline:
        seen = client.get(_url(f"/tasks/{task_id}")).json()["task"]["status"]
        if seen == target:
            return
        time.sleep(0.03)
    raise AssertionError(f"{task_id} is {seen}, expected {target}")


# ---- templates, GET, runner status ----


def test_templates_endpoint(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        body = client.get("/api/execution/templates").json()
    assert [t["name"] for t in body["templates"]] == [
        "go", "java", "python", "typescript", "node", "rust", "cpp", "php", "csharp", "ruby"]
    assert body["templates"][0]["image"] == templates.GO_IMAGE


def test_get_execution_defaults_and_images(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        body = client.get(_url("/execution")).json()
        assert client.get("/api/projects/nope/execution").status_code == 404
    assert body["settings"]["enabled"] is False and body["run_seats"] == []
    assert body["runner"] == {"mode": "fake", "ok": True}
    assert templates.GO_IMAGE in body["images"] and templates.JAVA_IMAGE in body["images"]


class HealthyRemote(RemoteRunner):
    def __init__(self, healthy: bool) -> None:
        super().__init__("http://runner:8000", "/nope")
        self.healthy = healthy

    def health(self):
        if not self.healthy:
            raise OSError("down")
        return {"status": "ok", "docker": True}


@pytest.mark.parametrize("runner,expected", [
    (None, {"mode": "off", "ok": False}),
    (FakeRunner(), {"mode": "fake", "ok": True}),
    (HealthyRemote(True), {"mode": "remote", "ok": True}),
    (HealthyRemote(False), {"mode": "remote", "ok": False}),
])
def test_runner_status_in_health_snapshot_and_execution(tmp_path, runner, expected):
    _project(tmp_path)
    with TestClient(World(runner).app(tmp_path)) as client:
        assert client.get("/api/health").json()["runner"] == expected
        assert client.get(_url("/execution")).json()["runner"] == expected
        with client.websocket_connect(f"/ws/{PROJECT}") as ws:
            assert ws.receive_json()["data"]["runner"] == expected


def test_runner_status_default_mode_is_off_without_env(tmp_path):
    _project(tmp_path)
    with TestClient(World().app(tmp_path)) as client:
        assert client.get("/api/health").json()["runner"] == {"mode": "off", "ok": False}


# ---- PUT: status codes and when it takes effect ----


def test_put_idle_is_200_stored_and_visible(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        r = client.put(_url("/execution"), json=go_settings())
        assert (r.status_code, r.json()["effective"]) == (200, "now")
        assert r.json()["settings"]["enabled"] is True
        assert client.get(_url("/execution")).json()["settings"]["image"] == templates.GO_IMAGE
    assert world.settings()["execution"]["enabled"] is True and world.settings()["llm"] == "mock"


@pytest.mark.parametrize("payload,field", [
    (go_settings(total_timeout_s=5000), "total_timeout_s"),
    (go_settings(env={"API_KEY": "x"}), "env"),
    (go_settings(commands=[{"argv": [], "required": True}]), "commands.0.argv"),
    (go_settings(image="ubuntu:22.04"), "execution"),
    ({"enabled": True, "image": templates.GO_IMAGE, "commands": []}, "execution"),
    ({"unknown": 1}, "unknown"),
])
def test_put_invalid_is_422_and_changes_nothing(tmp_path, payload, field):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        r = client.put(_url("/execution"), json=payload)
        assert r.status_code == 422 and any(e["field"] == field for e in r.json()["errors"]), r.json()
        assert client.get(_url("/execution")).json()["settings"]["enabled"] is False
    assert "execution" not in world.settings()


def test_put_non_json_and_non_object(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        assert client.put(_url("/execution"), content=b"nope").status_code == 422
        assert client.put(_url("/execution"), json=[1]).status_code == 422


def test_enabling_with_runner_off_is_409_but_saving_disabled_is_fine(tmp_path):
    _project(tmp_path)
    world = World(None)
    with TestClient(world.app(tmp_path)) as client:
        r = client.put(_url("/execution"), json=go_settings())
        assert r.status_code == 409 and "RUNNER_MODE=off" in r.json()["detail"]
        assert "execution" not in world.settings()
        assert client.put(_url("/execution"), json=go_settings(enabled=False)).status_code == 200


def test_file_mode_cannot_write_but_can_read(tmp_path):
    _project(tmp_path)
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        assert client.get(_url("/execution")).status_code == 200
        r = client.put(_url("/execution"), json=go_settings(enabled=False))
        assert r.status_code == 409 and "TASK_STORE=db" in r.json()["detail"]


def test_put_while_a_task_runs_is_202_and_applies_with_the_next_task(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        assert client.put(_url("/execution"), json=go_settings()).status_code == 200
        assert client.post(_url("/agents"), json=RUN_AGENT).status_code == 201
        body = client.post(_url("/tasks"), json={"title": "hold", "approval": "after_swe"}).json()
        tid = body["task"]["id"]
        wait_status(client, tid, "awaiting_approval")
        changed = go_settings(image=templates.JAVA_IMAGE, commands=templates.get_template("java").model_dump()["commands"])
        r = client.put(_url("/execution"), json=changed)
        assert (r.status_code, r.json()["effective"]) == (202, "next_task")
        assert r.json()["settings"]["image"] == templates.JAVA_IMAGE
        agents = {a["id"]: a for a in client.get(_url("/agents")).json()["agents"]}
        # the seat's view shows the new image once the lineup is applied; stored settings changed already
        assert world.settings()["execution"]["image"] == templates.JAVA_IMAGE
        client.post(_url(f"/tasks/{tid}/approve"))
        wait_status(client, tid, "done")


def test_disabling_with_a_run_seat_is_409(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        client.post(_url("/agents"), json=RUN_AGENT)
        r = client.put(_url("/execution"), json=go_settings(enabled=False))
        assert r.status_code == 409 and "執行" in r.json()["detail"]
        assert client.get(_url("/execution")).json()["settings"]["enabled"] is True
        client.delete(_url("/agents/runner"))
        assert client.put(_url("/execution"), json=go_settings(enabled=False)).status_code == 200


# ---- agents of kind run ----


def test_creating_a_run_agent_needs_execution_enabled(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        r = client.post(_url("/agents"), json=RUN_AGENT)
        assert r.status_code == 422 and any(e["field"] == "kind" for e in r.json()["errors"])
        assert [a["id"] for a in client.get(_url("/agents")).json()["agents"]] == ["pm", "swe", "qa"]
        client.put(_url("/execution"), json=go_settings())
        r = client.post(_url("/agents"), json=RUN_AGENT)
        assert r.status_code == 201, r.text
        view = r.json()["agent"]
        assert view["kind"] == "run" and view["look"] == "visor"
        assert view["effective_llm"] == {"provider": "sandbox", "model": "golang:1.27-bookworm",
                                         "source": "execution", "mock_reason": None}
        seats = client.get(_url("/agents")).json()["pipelines"][0]["seats"]
        assert seats == ["pm", "swe", "runner", "qa"]


@pytest.mark.parametrize("extra,field", [({"prompt": "do things"}, "prompt"),
                                          ({"llm": "mock"}, "llm"),
                                          ({"after": None}, "seats")])
def test_run_agent_rules(tmp_path, extra, field):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        r = client.post(_url("/agents"), json={**RUN_AGENT, **extra})
        assert r.status_code == 422 and any(e["field"] == field for e in r.json()["errors"]), r.json()
        assert "runner" not in [a["id"] for a in client.get(_url("/agents")).json()["agents"]]


def test_changing_an_agent_to_run_and_back(tmp_path):
    world = fake_world(tmp_path)
    designer = {"display_name": "設計師", "duty": "畫草圖", "prompt": "你是設計師", "kind": "make",
                "look": "beret", "id": "designer", "after": "swe"}
    with TestClient(world.app(tmp_path)) as client:
        assert client.post(_url("/agents"), json=designer).status_code == 201
        r = client.put(_url("/agents/designer"), json={"kind": "run", "look": "visor"})
        assert r.status_code == 422 and any(e["field"] == "kind" for e in r.json()["errors"])
        client.put(_url("/execution"), json=go_settings())
        r = client.put(_url("/agents/designer"), json={"kind": "run", "look": "visor"})
        assert r.status_code == 200, r.text
        assert r.json()["agent"]["kind"] == "run" and r.json()["agent"]["llm"] is None
        r = client.put(_url("/agents/designer"), json={"kind": "make", "prompt": "你是設計師"})
        assert r.status_code == 200 and r.json()["agent"]["kind"] == "make"


# ---- the whole thing through the runtime ----


def test_task_runs_through_the_run_seat_and_is_recorded(tmp_path):
    world = fake_world(tmp_path, fail_first=False)
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        client.post(_url("/agents"), json=RUN_AGENT)
        tid = client.post(_url("/tasks"), json={"title": "hello"}).json()["task"]["id"]
        wait_status(client, tid, "done")
        detail = client.get(_url(f"/tasks/{tid}")).json()
    runner = world.runner
    assert len(runner.created) == 1 and runner.created[0]["image"] == templates.GO_IMAGE
    files = runner.created[0]["tar"]
    assert b"hello.go" in files and b"hello_test.go" in files  # the Mock SWE handed over its manifest
    ex = detail["runs"][0]["executions"]
    assert [(e["station"], e["seq"], e["passed"]) for e in ex] == [("runner", 1, True)]
    assert ex[0]["report_url"].endswith("_runner_report.md")
    assert any(d["name"].endswith("_runner_report.md") for d in detail["deliverables"])
    assert [o["station"] for o in detail["agent_outputs"]] == ["pm", "swe", "runner", "qa"]
    assert detail["runs"][0]["seats"][2] == {"id": "runner", "display_name": "執行", "look": "visor", "kind": "run"}


def test_ac3_through_the_runtime_one_rework(tmp_path, monkeypatch):
    monkeypatch.setenv("MOCK_RUN_FAIL_FIRST", "1")
    world = fake_world(tmp_path, fail_first=True)
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        client.post(_url("/agents"), json=RUN_AGENT)
        tid = client.post(_url("/tasks"), json={"title": "hello"}).json()["task"]["id"]
        wait_status(client, tid, "done")
        detail = client.get(_url(f"/tasks/{tid}")).json()
    assert detail["task"]["rework_count"] == 1
    assert [e["passed"] for e in detail["runs"][0]["executions"]] == [False, True]
    # the second manifest (after the rework) is the fixed one: the broken source is gone from it
    assert b"exclamation" not in world.runner.created[1]["tar"] and b"exclamation" in world.runner.created[0]["tar"]


def test_default_lineup_is_untouched_by_the_station(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        tid = client.post(_url("/tasks"), json={"title": "plain"}).json()["task"]["id"]
        wait_status(client, tid, "done")
        detail = client.get(_url(f"/tasks/{tid}")).json()
    assert world.runner.created == [] and detail["runs"][0]["executions"] == []
    assert [s["id"] for s in detail["runs"][0]["seats"]] == ["pm", "swe", "qa"]


def test_run_seat_without_a_runner_fails_the_task_readably(tmp_path):
    _project(tmp_path)
    world = World(FakeRunner(step_delay_ms=0))
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        client.post(_url("/agents"), json=RUN_AGENT)
    # a new process without a runner (RUNNER_MODE=off) on the same database
    world.runner = None
    with TestClient(world.app(tmp_path)) as client:
        tid = client.post(_url("/tasks"), json={"title": "x"}).json()["task"]["id"]
        wait_status(client, tid, "failed")
        runs = client.get(_url(f"/tasks/{tid}")).json()["runs"]
    assert "RUNNER_MODE=off" in runs[0]["reason"]


# ---- execution.yaml ----


def test_execution_yaml_is_imported_once_and_the_database_wins_afterwards(tmp_path):
    _project(tmp_path, {"execution.yaml": "template: go\nenabled: true\ntotal_timeout_s: 200\n"})
    world = World(FakeRunner(step_delay_ms=0))
    with TestClient(world.app(tmp_path)) as client:
        s = client.get(_url("/execution")).json()["settings"]
        assert (s["enabled"], s["total_timeout_s"], s["image"]) == (True, 200, templates.GO_IMAGE)
        assert [c["argv"][0] for c in s["commands"]][:2] == ["gofmt", "go"]  # the rest from the template
    (tmp_path / PROJECT / "execution.yaml").write_text("template: go\nenabled: true\ntotal_timeout_s: 900\n")
    with TestClient(world.app(tmp_path)) as client:
        assert client.get(_url("/execution")).json()["settings"]["total_timeout_s"] == 200  # file ignored now
        client.put(_url("/execution"), json=go_settings(total_timeout_s=250))
    with TestClient(world.app(tmp_path)) as client:
        assert client.get(_url("/execution")).json()["settings"]["total_timeout_s"] == 250


@pytest.mark.parametrize("text", ["template: [", "- a\n- b\n", "template: go\nenv:\n  API_KEY: x\n", "template: cobol\n",
                                  "enabled: true\nimage: ubuntu:22.04\ncommands:\n  - argv: [ls]\n"])
def test_bad_execution_yaml_is_ignored(tmp_path, text):
    _project(tmp_path, {"execution.yaml": text})
    world = World(FakeRunner(step_delay_ms=0))
    with TestClient(world.app(tmp_path)) as client:
        assert client.get(_url("/execution")).json()["settings"]["enabled"] is False
    assert "execution" not in (world.settings() or {})


def test_execution_settings_survive_a_new_runtime(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        client.put(_url("/execution"), json=go_settings())
        client.post(_url("/agents"), json=RUN_AGENT)
    with TestClient(world.app(tmp_path)) as client:
        assert client.get(_url("/execution")).json()["settings"]["enabled"] is True
        assert client.get(_url("/agents")).json()["pipelines"][0]["seats"] == ["pm", "swe", "runner", "qa"]
