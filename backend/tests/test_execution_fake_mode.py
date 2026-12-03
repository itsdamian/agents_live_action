"""RUNNER_MODE=fake end to end with the Mock LLM (execution-station Task 20). No Docker.

Everything is driven by environment variables, like docker-compose would: the runner is built by
``build_runner()``, ``FAKE_RUNNER_FAIL_FIRST`` / ``MOCK_RUN_FAIL_FIRST`` make a run show one
rework, and the events are read from the WebSocket, i.e. exactly what the HUD (and a recording
for its replay) sees.
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

import config
from core.execution.runner_client import FakeRunner, RemoteRunner
from core.runtime import FactoryRuntime
from core.stores.memory import (
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app
from tests.test_execution_api import PROJECT, RUN_AGENT, _project, _url, go_settings

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="the run seat needs the graph engine"
)

# The events the HUD's note wall / desks react to, in the order they must arrive (on_event channel).
PASS_EVENTS = [
    ("task:created", None, None),
    ("station:update", "pm", "working"), ("station:update", "pm", "done"),
    ("station:update", "swe", "working"), ("station:update", "swe", "done"),
    ("station:update", "runner", "working"), ("station:update", "runner", "done"),
    ("run:executed", "runner", True),
    ("station:update", "qa", "working"), ("station:update", "qa", "done"),
    ("task:completed", None, None),
]
REWORK_EVENTS = [
    ("task:created", None, None),
    ("station:update", "pm", "working"), ("station:update", "pm", "done"),
    ("station:update", "swe", "working"), ("station:update", "swe", "done"),
    ("station:update", "runner", "working"), ("station:update", "runner", "done"),
    ("run:executed", "runner", False),
    ("station:update", "swe", "rework"),
    ("station:update", "swe", "working"), ("station:update", "swe", "done"),
    ("station:update", "runner", "working"), ("station:update", "runner", "done"),
    ("run:executed", "runner", True),
    ("station:update", "qa", "working"), ("station:update", "qa", "done"),
    ("task:completed", None, None),
]
EXEC_TEXTS = [
    "執行 `gofmt -l .`（1/4）", "執行 `go build ./...`（2/4）", "執行 `go vet ./...`（3/4）", "執行 `go test ./...`（4/4）",
]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FORCE_MOCK", "true")
    monkeypatch.setenv("MOCK_LLM_DELAY", "0")
    monkeypatch.setenv("RUNNER_MODE", "fake")
    for name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "MOCK_STEP_DELAY_MS",
                 "FAKE_RUNNER_FAIL_FIRST", "MOCK_RUN_FAIL_FIRST", "RUNNER_IMAGE_ALLOWLIST"):
        monkeypatch.delenv(name, raising=False)


def run_flow(tmp_path: Path, monkeypatch, *, fail_first: bool, delay_ms: int | None = None):
    """One task through pm -> swe -> runner -> qa; returns ``(messages with arrival times, detail, runtime)``."""

    if fail_first:
        monkeypatch.setenv("FAKE_RUNNER_FAIL_FIRST", "1")
        monkeypatch.setenv("MOCK_RUN_FAIL_FIRST", "1")
    if delay_ms is not None:
        monkeypatch.setenv("MOCK_STEP_DELAY_MS", str(delay_ms))
    _project(tmp_path)
    tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
    projects = InMemoryProjectRepository(tasks, runs)
    app = create_app(projects_dir=str(tmp_path))
    runtime = FactoryRuntime(projects_dir=tmp_path, task_store="db", task_repo=tasks, run_repo=runs,
                             project_repo=projects, lineup_repo=InMemoryLineupRepository(projects),
                             checkpointer=InMemorySaver())  # no runner passed: built from RUNNER_MODE
    app.state.runtime = runtime
    messages: list[tuple[float, dict]] = []
    with TestClient(app) as client:
        assert client.get("/api/health").json()["runner"] == {"mode": "fake", "ok": True}
        assert client.put(_url("/execution"), json=go_settings()).status_code == 200
        assert client.post(_url("/agents"), json=RUN_AGENT).status_code == 201
        with client.websocket_connect(f"/ws/{PROJECT}") as ws:
            assert ws.receive_json()["event"] == "snapshot"
            task_id = client.post(_url("/tasks"), json={"title": "hello"}).json()["task"]["id"]
            while True:
                message = ws.receive_json()
                messages.append((time.monotonic(), message))
                if message["event"] in ("task:completed", "task:failed"):
                    break
        detail = client.get(_url(f"/tasks/{task_id}")).json()
    return messages, detail, runtime


def station_events(messages):
    """The HUD-relevant on_event channel, as comparable tuples."""

    out = []
    for _, m in messages:
        e, d = m["event"], m["data"]
        if e == "station:update":
            out.append((e, d["station"], d["status"]))
        elif e == "run:executed":
            out.append((e, d["station"], d["passed"]))
        elif e in ("task:created", "task:completed", "task:failed"):
            out.append((e, None, None))
    return out


def runner_phases(messages):
    return [(d["phase"], d["text"], d["passed"]) for _, m in messages
            for d in [m["data"]] if m["event"] == "agent:phase" and d["station"] == "runner"]


# ---- the two flows ----


def test_passing_flow_has_a_fixed_event_sequence(tmp_path, monkeypatch):
    messages, detail, runtime = run_flow(tmp_path, monkeypatch, fail_first=False)
    assert station_events(messages) == PASS_EVENTS
    assert runner_phases(messages) == [
        ("intake", "收到 3 個檔案", None), ("exec", "準備沙盒…", None),
        *[("exec", t, None) for t in EXEC_TEXTS], ("verdict", "檢查通過", True),
    ]
    assert detail["task"]["status"] == "done" and detail["task"]["rework_count"] == 0
    assert isinstance(runtime.runner, FakeRunner) and len(runtime.runner.created) == 1


def test_fail_first_flow_shows_one_rework_then_passes(tmp_path, monkeypatch):
    messages, detail, runtime = run_flow(tmp_path, monkeypatch, fail_first=True)
    assert station_events(messages) == REWORK_EVENTS
    phases = runner_phases(messages)
    assert [p for p in phases if p[0] == "verdict"] == [("verdict", "退件 → SWE", False), ("verdict", "檢查通過", True)]
    assert [p[1] for p in phases if p[0] == "exec" and p[1].startswith("執行")] == EXEC_TEXTS * 2
    assert detail["task"]["rework_count"] == 1
    assert [e["passed"] for e in detail["runs"][0]["executions"]] == [False, True]
    created = runtime.runner.created
    assert [b"exclamation" in c["tar"] for c in created] == [True, False]  # broken first, fixed after the rework


def test_both_flows_are_repeatable(tmp_path, monkeypatch):
    first = station_events(run_flow(tmp_path / "a", monkeypatch, fail_first=True)[0])
    second = station_events(run_flow(tmp_path / "b", monkeypatch, fail_first=True)[0])
    assert first == second == REWORK_EVENTS


def test_run_executed_carries_no_output_text(tmp_path, monkeypatch):
    messages, _, _ = run_flow(tmp_path, monkeypatch, fail_first=True)
    for _, m in messages:
        if m["event"] == "run:executed":
            assert all("output" not in c for c in m["data"]["commands"])
            assert m["data"]["report_path"].endswith("_runner_report.md")


# ---- MOCK_STEP_DELAY_MS applies to the fake runner only ----


def test_step_delay_paces_the_fake_runner_per_command(tmp_path, monkeypatch):
    messages, _, _ = run_flow(tmp_path, monkeypatch, fail_first=False, delay_ms=60)
    times = [t for t, m in messages if m["event"] == "agent:phase" and m["data"]["station"] == "runner"
             and m["data"]["text"].startswith("執行")]
    assert len(times) == 4
    assert times[-1] - times[0] >= 3 * 0.06 * 0.8  # each command waited about MOCK_STEP_DELAY_MS


def test_remote_runner_ignores_the_mock_delay(monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_STEP_DELAY_MS", "800")

    def handler(request):
        if request.url.path.endswith("/exec"):
            return httpx.Response(200, content=b'{"type":"exited","exit_code":0,"output":""}\n')
        return httpx.Response(201, json={"id": "w"})

    token = tmp_path / "token"
    token.write_text("t")
    runner = RemoteRunner("http://runner:8000", str(token), httpx.Client(transport=httpx.MockTransport(handler)))
    start = time.monotonic()
    ws = runner.create("img", {}, b"")
    runner.exec(ws, ["true"])
    assert time.monotonic() - start < 0.5


def test_default_fake_runner_does_not_wait_or_fail(tmp_path, monkeypatch):
    start = time.monotonic()
    messages, detail, _ = run_flow(tmp_path, monkeypatch, fail_first=False)
    assert station_events(messages) == PASS_EVENTS and time.monotonic() - start < 10
