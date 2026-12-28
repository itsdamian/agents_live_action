"""An execution station interrupted by a restart runs again: what it asks of the runner."""

from __future__ import annotations

import json

import httpx
import pytest

from agents import run_agent
from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.manifest import parse_manifest
from core.execution.runner_client import FakeRunner, RemoteRunner, RunnerUnavailable
from tests.pipeline_harness import make_task

MANIFEST = "```go path=main.go\npackage main\n```\n"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(run_agent, "RUNNER_POLL_S", 0.01)


def agent(runner):
    return RunAgent("runner", templates.get_template("go").model_copy(update={"enabled": True}), runner)


def run(runner, tmp_path, **context):
    parsed = parse_manifest([MANIFEST])
    assert not parsed.empty
    return agent(runner).run(make_task("T1"), {"manifest": parsed, **context}, tmp_path)


class Starting(FakeRunner):
    """Answers after ``after`` questions."""

    after = 3
    asked = 0

    def health(self):
        self.asked += 1
        if self.asked <= self.after:
            raise RunnerUnavailable("not yet")
        return {"docker": True}


def test_a_resumed_station_waits_for_a_runner_that_is_starting(tmp_path):
    runner, said = Starting(fail_first=False, step_delay_ms=0), []
    result = run(runner, tmp_path, wait_for_runner_s=5, on_progress=lambda text, i, n: said.append(text))
    assert result.success and result.meta["passed"] and runner.asked == 4
    assert said[0] == "等待 runner 啟動…" and said.count(said[0]) == 1


def test_it_does_not_wait_for_ever_nor_without_a_restart(tmp_path):
    runner = Starting(fail_first=False, step_delay_ms=0)
    runner.after = 10**9
    assert run(runner, tmp_path, wait_for_runner_s=0.05).success  # create decides
    runner.asked = 0
    run(runner, tmp_path)
    assert runner.asked == 0


def test_the_remote_runner_is_told_whose_sandbox_it_is(tmp_path):
    specs = []

    def answer(request):
        if request.url.path == "/v1/workspaces":
            body = request.read().decode("utf-8", "replace")
            specs.append(json.JSONDecoder().raw_decode(body[body.index('{"image"'):])[0])
            return httpx.Response(201, json={"id": "w1"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, text='{"type":"exited","exit_code":0}\n')

    token = tmp_path / "token"
    token.write_text("t")
    project = tmp_path / "shop"
    project.mkdir()
    runner = RemoteRunner("http://runner", str(token), httpx.Client(transport=httpx.MockTransport(answer)))
    assert run(runner, project).success
    assert specs[0]["owner"] == "shop/T1/runner"
