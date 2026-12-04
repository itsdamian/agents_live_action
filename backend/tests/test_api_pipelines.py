"""Adding, changing and removing lines over REST, and a task naming its line (live-action-hud plan 10.1; Task 43).

``POST /pipelines`` adds a line (never the default, at most three), usable at once; ``PUT
/pipelines/{pid}`` changes any line's seats, name or rule; ``DELETE /pipelines/{pid}`` takes a line away
(not the default one, nor one a task is on). ``POST /tasks`` takes ``pipeline``. Agents are created on a
named line, deleted off every line, and the YAML import carries every line. The execution station's
master switch can not be turned off while a run agent sits on any line. In-memory repositories, the
Mock LLM, a fake runner, no Docker.
"""

from __future__ import annotations

import pytest
import yaml
from fastapi.testclient import TestClient

import config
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
    config.get_pipeline_engine() != "langgraph", reason="lines are written only with the graph engine"
)

FAST = {"id": "fast", "name": "快線", "seats": ["pm", "swe"], "route": {"priority_in": ["high"]}}
DESIGNER = {"id": "designer", "display_name": "設計師", "duty": "畫介面", "kind": "make", "look": "beret",
            "prompt": "你是設計師。"}


def _lines(client) -> dict[str, dict]:
    return {p["id"]: p for p in client.get(_url("/pipelines")).json()["pipelines"]}


def _world(tmp_path):
    world = fake_world(tmp_path)
    return world, world.app(tmp_path)


def _stored(app, pipeline_id):
    runtime = app.state.runtime
    return runtime.run_on_loop(runtime.lineup_repo.get_pipeline(PROJECT, pipeline_id))


# -- POST /pipelines ---------------------------------------------------------------------------------


def test_a_new_line_is_added_and_listed_with_its_rule(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        r = client.post(_url("/pipelines"), json=FAST)
        assert r.status_code == 201, r.text
        assert r.json() == {"pipeline": {"id": "fast", "name": "快線", "seats": ["pm", "swe"], "pending_seats": None,
                                         "is_default": False, "route": {"priority_in": ["high"]}},
                            "effective": "now"}
        lines = _lines(client)
        assert list(lines) == ["main", "fast"] and lines["main"]["is_default"] is True
        assert _stored(app, "fast").route == {"priority_in": ["high"]}
        # Without an id one is made; without a rule the line takes only tasks that name it.
        r = client.post(_url("/pipelines"), json={"name": "第三線", "seats": ["swe", "qa"]})
        assert r.status_code == 201 and r.json()["pipeline"]["id"] == "line-2"
        assert r.json()["pipeline"]["route"] is None


@pytest.mark.parametrize(("body", "status", "fragment"), [
    ({"name": "x", "seats": ["pm"], "id": "Bad Id"}, 422, "id"),
    ({"name": " ", "seats": ["pm"]}, 422, "名稱"),
    ({"name": "x", "seats": "pm"}, 422, "seats"),
    ({"name": "x", "seats": ["pm"], "colour": "red"}, 422, "不認得"),
    ({"name": "x", "seats": ["pm"], "route": {"priority_in": ["urgent"]}}, 422, "priority_in"),
    ({"name": "x", "seats": ["pm"], "route": {"title_regex": "("}}, 422, "正規表示式"),
    ({"name": "x", "seats": ["ghost"]}, 422, "ghost"),
    ({"name": "x", "seats": ["qa", "pm"]}, 422, "第一席"),
    ({"name": "x", "seats": ["pm"], "id": "main"}, 409, "main"),
])
def test_a_bad_new_line_is_refused_and_nothing_is_stored(tmp_path, body, status, fragment):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        r = client.post(_url("/pipelines"), json=body)
        assert r.status_code == status, r.text
        assert fragment in r.text
        assert list(_lines(client)) == ["main"]


def test_at_most_three_lines(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        for n in range(2):
            assert client.post(_url("/pipelines"), json={"name": f"線{n}", "seats": ["pm"]}).status_code == 201
        r = client.post(_url("/pipelines"), json={"name": "第四", "seats": ["pm"]})
        assert r.status_code == 409 and "3" in r.json()["detail"]


# -- PUT /pipelines/{pid} ------------------------------------------------------------------------------


def test_any_line_can_change_its_seats_name_and_rule(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        r = client.put(_url("/pipelines/fast"), json={"seats": ["pm", "swe", "qa"]})
        assert r.status_code == 200 and r.json()["pipeline"]["seats"] == ["pm", "swe", "qa"]
        r = client.put(_url("/pipelines/fast"), json={"name": "急件線", "route": {"title_regex": "urgent"}})
        assert r.status_code == 200, r.text
        assert r.json()["pipeline"] == {"id": "fast", "name": "急件線", "seats": ["pm", "swe", "qa"], "pending_seats": None,
                                        "is_default": False, "route": {"title_regex": "urgent"}}
        stored = _stored(app, "fast")
        assert (stored.name, stored.route, stored.seats) == ("急件線", {"title_regex": "urgent"}, ("pm", "swe", "qa"))
        assert client.put(_url("/pipelines/fast"), json={"route": None}).json()["pipeline"]["route"] is None
        assert client.put(_url("/pipelines/main"), json={"name": "主要"}).json()["pipeline"]["name"] == "主要"


@pytest.mark.parametrize(("path", "body", "status", "fragment"), [
    ("/pipelines/main", {"route": {"title_regex": "x"}}, 422, "預設線"),
    ("/pipelines/fast", {"route": {"nope": 1}}, 422, "多了"),
    ("/pipelines/fast", {}, 422, "seats"),
    ("/pipelines/fast", {"name": ""}, 422, "名稱"),
    ("/pipelines/fast", {"seats": ["ghost"]}, 422, "ghost"),
    ("/pipelines/side", {"seats": ["pm"]}, 404, "side"),
])
def test_a_bad_change_of_a_line_is_refused(tmp_path, path, body, status, fragment):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        r = client.put(_url(path), json=body)
        assert r.status_code == status, r.text
        assert fragment in r.text
        assert _lines(client)["fast"]["route"] == FAST["route"]


# -- DELETE /pipelines/{pid} and tasks naming a line -----------------------------------------------------


def test_a_task_names_its_line_and_a_line_with_a_task_on_it_can_not_be_removed(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        assert client.post(_url("/tasks"), json={"title": "t", "pipeline": "nope"}).status_code == 422
        r = client.post(_url("/tasks"), json={"title": "gated", "pipeline": "fast", "approval": "after_swe"})
        assert r.status_code == 201 and r.json()["task"]["pipeline_id"] == "fast"
        task_id = r.json()["task"]["id"]
        wait_status(client, task_id, "awaiting_approval")

        r = client.delete(_url("/pipelines/fast"))
        assert r.status_code == 409 and task_id in r.json()["detail"]
        assert client.delete(_url("/pipelines/main")).status_code == 409
        assert client.delete(_url("/pipelines/nope")).status_code == 404

        assert client.post(_url(f"/tasks/{task_id}/approve")).status_code == 200
        wait_status(client, task_id, "done")
        history = client.get(_url("/history"), params={"pipeline": "fast"}).json()
        assert [item["task_id"] for item in history["items"]] == [task_id]

        r = client.delete(_url("/pipelines/fast"))
        assert r.status_code == 200 and r.json() == {"pipeline_id": "fast", "effective": "now"}
        assert list(_lines(client)) == ["main"] and _stored(app, "fast") is None
        # A task that still names the removed line runs on the default one.
        r = client.post(_url("/tasks"), json={"title": "after", "priority": "high"})
        wait_status(client, r.json()["task"]["id"], "done")


def test_a_task_routed_by_the_rule_and_a_plain_one(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        urgent = client.post(_url("/tasks"), json={"title": "u", "priority": "high"}).json()["task"]["id"]
        plain = client.post(_url("/tasks"), json={"title": "p"}).json()["task"]["id"]
        wait_status(client, urgent, "done")
        wait_status(client, plain, "done")
        items = {i["task_id"]: i for i in client.get(_url("/history")).json()["items"]}
        assert (items[urgent]["pipeline_id"], items[plain]["pipeline_id"]) == ("fast", "main")
        assert [s["id"] for s in items[urgent]["seats"]] == ["pm", "swe"]


# -- agents on several lines -------------------------------------------------------------------------------


def test_an_agent_is_created_on_a_named_line_and_deleted_off_every_line(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        assert client.post(_url("/agents"), json={**DESIGNER, "pipeline_id": "nope"}).status_code == 422
        r = client.post(_url("/agents"), json={**DESIGNER, "pipeline_id": "fast", "after": "pm"})
        assert r.status_code == 201, r.text
        lines = _lines(client)
        assert lines["fast"]["seats"] == ["pm", "designer", "swe"] and "designer" not in lines["main"]["seats"]
        client.put(_url("/pipelines/main"), json={"seats": ["pm", "designer", "swe", "qa"]})
        assert client.delete(_url("/agents/designer")).status_code == 200
        lines = _lines(client)
        assert lines["fast"]["seats"] == ["pm", "swe"] and lines["main"]["seats"] == ["pm", "swe", "qa"]
        assert "designer" not in {a["id"] for a in client.get(_url("/agents")).json()["agents"]}


def test_an_agent_whose_leaving_would_break_another_line_stays(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/agents"), json={**DESIGNER, "after": "pm"})
        assert client.post(_url("/pipelines"), json={"id": "draw", "name": "畫", "seats": ["designer"]}).status_code == 201
        r = client.delete(_url("/agents/designer"))
        assert r.status_code == 409 and "draw" in r.json()["detail"]
        assert _lines(client)["main"]["seats"] == ["pm", "designer", "swe", "qa"]


def test_the_execution_switch_stays_on_while_a_run_agent_sits_on_another_line(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        assert client.put(_url("/execution"), json=go_settings()).status_code == 200
        client.post(_url("/pipelines"), json={"id": "build", "name": "建置", "seats": ["pm", "swe"]})
        r = client.post(_url("/agents"), json={**RUN_AGENT, "pipeline_id": "build"})
        assert r.status_code == 201, r.text
        assert _lines(client)["build"]["seats"] == ["pm", "swe", "runner"]
        assert "runner" not in _lines(client)["main"]["seats"]
        r = client.put(_url("/execution"), json=go_settings(enabled=False))
        assert r.status_code == 409


# -- the YAML import carries every line ----------------------------------------------------------------------


def test_export_and_import_keep_every_line_and_an_import_can_add_and_remove_lines(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        text = client.get(_url("/agents/export")).text
        r = client.post(_url("/agents/import"), content=text, headers={"Content-Type": "application/yaml"})
        assert r.status_code == 200, r.text
        assert [(p["id"], p["seats"], p["route"]) for p in r.json()["pipelines"]] == [
            ("main", ["pm", "swe", "qa"], None), ("fast", ["pm", "swe"], {"priority_in": ["high"]})]

        doc = yaml.safe_load(text)
        doc["pipelines"] = [doc["pipelines"][0], {"id": "slow", "name": "慢線", "seats": ["pm", "qa"],
                                                  "route": {"priority_in": ["low"]}}]
        r = client.post(_url("/agents/import"), content=yaml.safe_dump(doc, allow_unicode=True),
                        headers={"Content-Type": "application/yaml"})
        assert r.status_code == 200, r.text
        assert list(_lines(client)) == ["main", "slow"] and _stored(app, "fast") is None
        low = client.post(_url("/tasks"), json={"title": "l", "priority": "low"}).json()["task"]["id"]
        wait_status(client, low, "done")
        item = next(i for i in client.get(_url("/history")).json()["items"] if i["task_id"] == low)
        assert item["pipeline_id"] == "slow"

        doc["pipelines"] = [{**doc["pipelines"][0], "id": "other"}]
        r = client.post(_url("/agents/import"), content=yaml.safe_dump(doc, allow_unicode=True),
                        headers={"Content-Type": "application/yaml"})
        assert r.status_code == 422 and "main" in r.text


def test_file_mode_takes_only_the_one_line(tmp_path, monkeypatch):
    from main import create_app

    (tmp_path / PROJECT).mkdir()
    (tmp_path / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        assert client.post(_url("/tasks"), json={"title": "t", "pipeline": "fast"}).status_code == 422
        assert client.post(_url("/tasks"), json={"title": "t", "pipeline": "main"}).status_code == 201
        assert client.post(_url("/pipelines"), json=FAST).status_code == 409
        assert client.delete(_url("/pipelines/main")).status_code == 409


def test_changes_waiting_on_two_lines_keep_an_agent_added_in_between(tmp_path):
    # QA gate G: main's change and fast's change both wait for a task; then a designer joins main.
    # Applying them must not leave the orchestrator without the designer's instance.
    _, app = _world(tmp_path)
    orch = app.state.runtime.orchestrators
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        gated = client.post(_url("/tasks"), json={"title": "gated", "approval": "after_swe"}).json()["task"]["id"]
        wait_status(client, gated, "awaiting_approval")
        assert client.put(_url("/pipelines/main"), json={"seats": ["pm", "swe"]}).status_code == 202
        # Each line waits only for its own task (Task 44): fast is idle, its change applies now.
        assert client.put(_url("/pipelines/fast"), json={"seats": ["pm", "swe", "qa"]}).status_code == 200
        r = client.post(_url("/agents"), json={**DESIGNER, "pipeline_id": "main", "after": "pm"})
        assert r.status_code == 201 and r.json()["effective"] == "next_task", r.text
        assert client.post(_url(f"/tasks/{gated}/approve")).status_code == 200
        wait_status(client, gated, "done")
        lines = _lines(client)
        assert (lines["main"]["seats"], lines["fast"]["seats"]) == (["pm", "designer", "swe"], ["pm", "swe", "qa"])
        assert "designer" in orch[PROJECT]._agents
        after = client.post(_url("/tasks"), json={"title": "after"}).json()["task"]["id"]
        wait_status(client, after, "done")


def _gate(client, **extra) -> str:
    tid = client.post(_url("/tasks"), json={"title": "gated", "approval": "after_swe", **extra}).json()["task"]["id"]
    wait_status(client, tid, "awaiting_approval")
    return tid


def _run(client, **extra) -> None:
    wait_status(client, client.post(_url("/tasks"), json={"title": "next", **extra}).json()["task"]["id"], "done")


def test_an_agent_rebuilt_while_changes_wait_is_the_one_used_after_them(tmp_path):
    # QA gate G: a waiting change carried the old SWE; the rebuilt one (new prompt) has to win.
    _, app = _world(tmp_path)
    runtime = app.state.runtime
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        gated = _gate(client)
        old = runtime._agent_instances[PROJECT]["swe"]
        fast = runtime.orchestrators[PROJECT].orchestrator("fast")
        old_fast = fast._agents["swe"]
        assert old_fast is not old  # every line runs on its own instances (Task 45)
        assert client.put(_url("/pipelines/fast"), json={"seats": ["pm", "swe", "qa"]}).status_code == 200
        assert client.put(_url("/agents/swe"), json={"prompt": "改過的 SWE"}).status_code == 202
        new = runtime._agent_instances[PROJECT]["swe"]
        assert new is not old
        # The idle line takes its own rebuilt SWE at once.
        assert fast._agents["swe"] is not old_fast and fast._agents["swe"] is not new
        assert fast._agents["swe"].config.system_prompt == "改過的 SWE"
        assert client.put(_url("/pipelines/main"), json={"seats": ["pm", "swe"]}).status_code == 202
        assert client.post(_url(f"/tasks/{gated}/approve")).status_code == 200
        wait_status(client, gated, "done")
        assert runtime.orchestrators[PROJECT]._agents["swe"] is new
        assert runtime.orchestrators[PROJECT].orchestrator("main")._agents["swe"] is new
        _run(client)
        _run(client, pipeline="fast")


def test_an_agent_deleted_while_changes_wait_leaves_both_lines(tmp_path):
    _, app = _world(tmp_path)
    runtime = app.state.runtime
    with TestClient(app) as client:
        client.post(_url("/pipelines"), json=FAST)
        assert client.post(_url("/agents"), json={**DESIGNER, "pipeline_id": "fast", "after": "pm"}).status_code == 201
        assert client.put(_url("/pipelines/main"), json={"seats": ["pm", "designer", "swe", "qa"]}).status_code == 200
        gated = _gate(client, pipeline="fast")
        assert client.put(_url("/pipelines/main"), json={"seats": ["pm", "designer", "swe"]}).status_code == 200
        assert client.delete(_url("/agents/designer")).status_code == 202  # fast is busy with the task
        assert client.post(_url(f"/tasks/{gated}/approve")).status_code == 200
        wait_status(client, gated, "done")
        assert all("designer" not in line["seats"] for line in _lines(client).values())
        assert "designer" not in {a["id"] for a in client.get(_url("/agents")).json()["agents"]}
        _run(client)
        _run(client, pipeline="fast")
        # The same id again: the fresh instance is the one the line uses.
        assert client.post(_url("/agents"), json={**DESIGNER, "after": "pm"}).status_code == 201
        assert runtime.orchestrators[PROJECT]._agents["designer"] is runtime._agent_instances[PROJECT]["designer"]
        _run(client)
