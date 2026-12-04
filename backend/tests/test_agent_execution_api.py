"""Each run agent may have its own execution settings (live-action-hud plan 10.2a E-c, E-c1, E-c2).

``agents.execution`` null = follow the project's settings (the old behaviour, AC-MP5); set = its own
template / image / commands. The project's ``enabled`` stays the master switch. In-memory repositories,
a fake runner, no Docker.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from core.execution import templates
from tests.test_execution_api import (  # noqa: F401  (the env fixture comes with the module)
    PROJECT,
    RUN_AGENT,
    _env,
    _url,
    fake_world,
    go_settings,
    wait_status,
)

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="the execution endpoints write only with the graph engine"
)

JAVA = {k: v for k, v in templates.get_template("java").model_dump().items() if k != "enabled"}
JAVA_RUNNER = {**RUN_AGENT, "id": "java-runner", "display_name": "Java 執行"}


def _setup(client, *seats) -> None:
    assert client.put(_url("/execution"), json=go_settings()).status_code == 200
    for seat in seats:
        r = client.post(_url("/agents"), json=seat)
        assert r.status_code == 201, r.text


def _instance(world_app, agent_id):
    runtime = world_app.state.runtime
    return runtime._agent_instances[PROJECT][agent_id]


def _view(client, agent_id):
    return next(a for a in client.get(_url("/agents")).json()["agents"] if a["id"] == agent_id)


def test_a_new_run_agent_follows_the_project_settings(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, RUN_AGENT)
        body = client.get(_url("/agents/runner/execution")).json()
        assert body["follows_default"] is True and body["settings"] is None
        assert body["effective_settings"]["image"] == templates.GO_IMAGE
        assert body["effective_settings"]["enabled"] is True
        overview = client.get(_url("/execution")).json()
        assert overview["run_agents"] == [{"id": "runner", "display_name": RUN_AGENT["display_name"], "follows_default": True}]
        assert _instance(app, "runner").settings.image == templates.GO_IMAGE


def test_own_settings_are_used_by_that_agent_only_and_show_on_its_badge(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, RUN_AGENT, JAVA_RUNNER)
        r = client.put(_url("/agents/java-runner/execution"), json=JAVA)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["effective"] == "now" and body["follows_default"] is False
        assert body["settings"] == JAVA and "enabled" not in body["settings"]
        assert body["effective_settings"]["image"] == templates.JAVA_IMAGE
        assert body["effective_settings"]["enabled"] is True  # the project's master switch
        assert _instance(app, "java-runner").settings.image == templates.JAVA_IMAGE
        assert _instance(app, "java-runner").settings.commands[0].argv[0] == "mvn"
        assert _instance(app, "runner").settings.image == templates.GO_IMAGE  # the other one is untouched
        assert _view(client, "java-runner")["effective_llm"]["model"].startswith("ala-sandbox-java")
        assert _view(client, "runner")["effective_llm"]["model"].startswith("golang")
        follows = {a["id"]: a["follows_default"] for a in client.get(_url("/execution")).json()["run_agents"]}
        assert follows == {"runner": True, "java-runner": False}


def test_ac_mp5_changing_the_project_moves_followers_but_not_agents_with_their_own(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, RUN_AGENT, JAVA_RUNNER)
        assert client.put(_url("/agents/java-runner/execution"), json=JAVA).status_code == 200
        longer = go_settings(total_timeout_s=900)
        assert client.put(_url("/execution"), json=longer).status_code == 200
        assert _instance(app, "runner").settings.total_timeout_s == 900  # follows the project
        assert _instance(app, "java-runner").settings.total_timeout_s == JAVA["total_timeout_s"]


def test_null_goes_back_to_following_the_project(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, JAVA_RUNNER)
        assert client.put(_url("/agents/java-runner/execution"), json=JAVA).status_code == 200
        r = client.put(_url("/agents/java-runner/execution"), content="null", headers={"Content-Type": "application/json"})
        assert r.status_code == 200 and r.json()["follows_default"] is True and r.json()["settings"] is None
        assert _instance(app, "java-runner").settings.image == templates.GO_IMAGE


def test_refusals(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        _setup(client, RUN_AGENT)
        assert client.get(_url("/agents/nobody/execution")).status_code == 404
        assert client.put(_url("/agents/nobody/execution"), json=JAVA).status_code == 404
        r = client.get(_url("/agents/swe/execution"))
        assert r.status_code == 422 and "不是執行站" in r.json()["detail"]
        assert client.put(_url("/agents/swe/execution"), json=JAVA).status_code == 422
        bad = client.put(_url("/agents/runner/execution"), json={**JAVA, "image": "ubuntu:22.04"})
        assert bad.status_code == 422 and bad.json()["errors"]
        none = client.put(_url("/agents/runner/execution"), json={**JAVA, "commands": []})
        assert none.status_code == 422  # needs a required command, like the project's
        assert client.put(_url("/agents/runner/execution"), json=["not", "an", "object"]).status_code == 422
        # nothing was stored by the refusals
        assert client.get(_url("/agents/runner/execution")).json()["follows_default"] is True


def test_the_project_switch_stays_the_master(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, JAVA_RUNNER)
        assert client.put(_url("/agents/java-runner/execution"), json=JAVA).status_code == 200
        # turning the station off is still refused while a run seat exists (existing rule)
        r = client.put(_url("/execution"), json=go_settings(enabled=False))
        assert r.status_code == 409
        client.delete(_url("/agents/java-runner"))
        assert client.put(_url("/execution"), json=go_settings(enabled=False)).status_code == 200


def test_a_change_while_a_task_runs_is_202_and_applies_with_the_next_task(tmp_path):
    world = fake_world(tmp_path)
    app = world.app(tmp_path)
    with TestClient(app) as client:
        _setup(client, RUN_AGENT)
        tid = client.post(_url("/tasks"), json={"title": "hold", "approval": "after_swe"}).json()["task"]["id"]
        wait_status(client, tid, "awaiting_approval")
        r = client.put(_url("/agents/runner/execution"), json=JAVA)
        assert (r.status_code, r.json()["effective"]) == (202, "next_task")
        assert r.json()["settings"]["image"] == templates.JAVA_IMAGE  # stored at once
        client.post(_url(f"/tasks/{tid}/approve"))
        wait_status(client, tid, "done")


def test_file_mode_cannot_write(tmp_path):
    from main import create_app
    from tests.test_execution_api import _project

    _project(tmp_path)
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        r = client.put(_url("/agents/runner/execution"), json=JAVA)
        assert r.status_code == 409 and "TASK_STORE=db" in r.json()["detail"]


def test_own_settings_survive_a_restart(tmp_path):
    world = fake_world(tmp_path)
    with TestClient(world.app(tmp_path)) as client:
        _setup(client, JAVA_RUNNER)
        assert client.put(_url("/agents/java-runner/execution"), json=JAVA).status_code == 200
    app = world.app(tmp_path)  # same repositories, a new process
    with TestClient(app) as client:
        body = client.get(_url("/agents/java-runner/execution")).json()
        assert body["follows_default"] is False and body["settings"]["image"] == templates.JAVA_IMAGE
        assert _instance(app, "java-runner").settings.image == templates.JAVA_IMAGE
