"""What the frontend needs to manage lines (live-action-hud Task 43b).

With several lines, ``pipeline:updated`` carries the line's ``route`` and ``is_default`` (the HUD keeps
them in its state; before, a rule changed over REST never reached it). A project with one line sends the
event exactly as before. A task's detail names the line it asked for (``pipeline_id``, only when it
named one) and each run the line it ran on, so a task routed by a rule shows its line too.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

import config
from models.lineup import BUILTIN_SEATS, Lineup
from tests.pipeline_harness import make_project
from tests.test_api_pipelines import FAST as FAST_BODY
from tests.test_api_pipelines import _world
from tests.test_execution_api import _env, _url, wait_status  # noqa: F401  (the env fixture comes with the module)
from tests.test_pipeline_lines import FAST, MAIN, lines
from tests.test_project_pipelines import facade

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)

PM, SWE, QA = BUILTIN_SEATS


def updated(seen) -> list[dict]:
    return [d["pipeline"] for e, d, *_ in seen if e == "pipeline:updated"]


def test_one_orchestrator_with_two_lines_names_each_lines_rule_and_default(tmp_path):
    orch, seen = lines(make_project(tmp_path, []), MAIN, FAST, routes={"fast": {"priority_in": ["critical"]}})

    async def scenario():
        await orch.request_lineup(Lineup("fast", (PM, SWE, QA)), {})
        await orch.request_lineup(Lineup("main", (PM, QA)), {})
        orch.set_route("fast", {"title_regex": "urgent"})
        await orch.announce_line("fast", "急件線")

    asyncio.run(scenario())
    # (The name a lineup change sends is not what this test is about.)
    assert [{k: v for k, v in p.items() if k != "name"} for p in updated(seen)] == [
        {"id": "fast", "seats": ["pm", "swe", "qa"], "route": {"priority_in": ["critical"]}, "is_default": False},
        {"id": "main", "seats": ["pm", "qa"], "route": None, "is_default": True},
        {"id": "fast", "seats": ["pm", "swe", "qa"], "route": {"title_regex": "urgent"}, "is_default": False},
    ]


def test_one_line_sends_the_event_as_before(tmp_path):
    orch, seen = lines(make_project(tmp_path, []), MAIN)
    asyncio.run(orch.request_lineup(Lineup("main", (PM, SWE)), {}))
    assert [list(p) for p in updated(seen)] == [["id", "name", "seats"]]


def test_the_facade_names_rule_and_default_while_it_has_several_lines(tmp_path):
    pipes, seen = facade(make_project(tmp_path, []))  # main + fast (critical)

    async def scenario():
        await pipes.add_line(Lineup("slow", (PM, SWE, QA)), {}, name="慢線", route={"title_regex": "docs"})
        await pipes.announce_line("main", "主線")
        pipes.set_route("fast", None)
        await pipes.announce_line("fast", "快線")
        await pipes.remove_line("slow")
        await pipes.remove_line("fast")
        await pipes.announce_line("main", "主線")  # one line again: as before

    asyncio.run(scenario())
    assert updated(seen) == [
        {"id": "slow", "name": "慢線", "seats": ["pm", "swe", "qa"], "route": {"title_regex": "docs"},
         "is_default": False},
        {"id": "main", "name": "主線", "seats": ["pm", "swe", "qa"], "route": None, "is_default": True},
        {"id": "fast", "name": "快線", "seats": ["pm", "swe"], "route": None, "is_default": False},
        {"id": "main", "name": "主線", "seats": ["pm", "swe", "qa"]},
    ]


def test_a_task_detail_names_the_line_it_asked_for_and_the_line_each_run_was_on(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        assert client.post(_url("/pipelines"), json=FAST_BODY).status_code == 201  # fast takes high
        named = client.post(_url("/tasks"), json={"title": "named", "pipeline": "fast"}).json()["task"]["id"]
        routed = client.post(_url("/tasks"), json={"title": "routed", "priority": "high"}).json()["task"]["id"]
        plain = client.post(_url("/tasks"), json={"title": "plain"}).json()["task"]["id"]
        for task_id in (named, routed, plain):
            wait_status(client, task_id, "done")
        detail = {t: client.get(_url(f"/tasks/{t}")).json() for t in (named, routed, plain)}

    assert detail[named]["task"]["pipeline_id"] == "fast"
    assert "pipeline_id" not in detail[routed]["task"] and "pipeline_id" not in detail[plain]["task"]
    assert [[r["pipeline_id"] for r in detail[t]["runs"]] for t in (named, routed, plain)] == [
        ["fast"], ["fast"], ["main"]]
