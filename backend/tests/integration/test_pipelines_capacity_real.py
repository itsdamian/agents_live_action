"""E-b: the runner's sandbox capacity and lines running at once (live-action-hud plan 10.2a; Task 47b).

The runner keeps at most ``RUNNER_MAX_WORKSPACES`` sandboxes; a request beyond that waits in its queue
(up to ``RUNNER_QUEUE_TIMEOUT_S``) instead of failing, and the backend's create timeout is longer than
that queue, so the wait never ends on the backend's side first. The default is 3, one per line a
project can have: three lines entering their execution stations together all run at once. With a
capacity of 1, the second line's run waits for the first sandbox and still passes. Real runner, real
Go image; needs Docker (skipped without it; fails when CI=true).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.run_agent import RunAgent
from agents.swe_agent import SWEAgent
from core.execution import runner_client, templates
from core.execution.runner_client import RemoteRunner
from core.llm_client import MockLLMClient
from core.pipeline import PipelineOrchestrator
from core.project_pipelines import ProjectPipelines
from models.lineup import DEFAULT_LINEUP
from tests.integration.conftest import _docker_unavailable_reason
from tests.integration.test_execution_e2e_real import GOOD, LINEUP, go_image  # noqa: F401  (fixture)
from tests.integration.test_pipelines_parallel_real import SandboxWatch, _sandboxes
from tests.integration.test_runner_client_real import IMAGE, MISSING_IMAGE, RUNNER_DIR, runner_service  # noqa: F401  (go_image needs it)
from tests.pipeline_harness import ScriptedClient, _make_config, make_project, make_task


@contextlib.contextmanager
def runner(tmp: Path, max_workspaces: int | None):
    """A runner process; ``max_workspaces=None`` leaves its default."""

    reason = _docker_unavailable_reason()
    if reason:
        if os.environ.get("CI", "").lower() == "true":
            pytest.fail(reason, pytrace=False)
        pytest.skip(reason)
    token_file = tmp / "token"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "RUNNER_TOKEN_FILE": str(token_file), "RUNNER_IMAGE_ALLOWLIST": f"{IMAGE},{MISSING_IMAGE}"}
    env.pop("RUNNER_MAX_WORKSPACES", None)
    if max_workspaces is not None:
        env["RUNNER_MAX_WORKSPACES"] = str(max_workspaces)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:get_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
        cwd=RUNNER_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail("runner exited: " + proc.stdout.read().decode(errors="replace"), pytrace=False)
            try:
                if token_file.exists():
                    h = {"Authorization": "Bearer " + token_file.read_text().strip()}
                    if httpx.get(url + "/health", headers=h, timeout=1).status_code == 200:
                        break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail("runner did not start", pytrace=False)
        yield url, str(token_file)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        import docker

        for c in docker.from_env().containers.list(all=True, filters={"label": "ala.runner=1"}):
            with contextlib.suppress(docker.errors.NotFound):
                c.remove(force=True, v=True)


def run_lines(project: Path, url: str, token_file: str, lines: list[str], tasks) -> tuple[list, SandboxWatch]:
    """Every line its own agents with a Go run seat; run ``tasks`` (one per line) at once."""

    events: list[tuple[str, dict, str]] = []
    agents_of: dict[str, dict] = {}

    def factory(pipeline_id: str):
        pm = PMAgent(_make_config("PM_agent", "Project Manager"),
                     llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0)
        swe = SWEAgent(_make_config("SWE_agent", "Software Engineer"),
                       llm_client=ScriptedClient("Software Engineer", "SWE_agent", [GOOD]), retry_wait_multiplier=0)
        qa = QAAgent(_make_config("QA_agent", "Quality Assurance"),
                     llm_client=ScriptedClient("Quality Assurance", "QA_agent"), retry_wait_multiplier=0)
        settings = templates.get_template("go").model_copy(update={"enabled": True})
        run = RunAgent("runner", settings, RemoteRunner(url, token_file), projects_dir=project)
        agents_of[pipeline_id] = {"pm": pm, "swe": swe, "qa": qa, "runner": run}
        return PipelineOrchestrator(
            project.name, project, pm, swe, qa,
            on_event=lambda e, d: events.append((e, d, pipeline_id)),
            write_status=True, write_deliverables=False, engine="langgraph",
            lineup=replace(DEFAULT_LINEUP, pipeline_id=pipeline_id),
        )

    pipes = ProjectPipelines(project.name, factory)
    pipes.agents_for = lambda pid, agents: agents_of[pid]
    pipes.adopt_lines([replace(LINEUP, pipeline_id=pid) for pid in lines], {})

    async def scenario():
        pipes.start()
        for task in tasks:
            pipes.enqueue(task)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 900
        while sum(e in ("task:completed", "task:failed") for e, _, _ in events) < len(tasks):
            assert loop.time() < deadline, "the tasks did not finish"
            await asyncio.sleep(0.05)
        await pipes.stop()

    with SandboxWatch() as watch:
        asyncio.run(scenario())
    return events, watch


def finished(events) -> dict[str, tuple[str, str]]:
    return {d["task"]["id"]: (e, line) for e, d, line in events if e in ("task:completed", "task:failed")}


def test_the_backend_waits_longer_than_the_runner_queues():
    # The runner's defaults, read from its source (it is another service, not importable here).
    source = (RUNNER_DIR / "app.py").read_text(encoding="utf-8")
    queue = re.search(r'"RUNNER_QUEUE_TIMEOUT_S", "(\d+)"', source)
    capacity = re.search(r'"RUNNER_MAX_WORKSPACES", "(\d+)"', source)
    assert queue and capacity
    assert runner_client.CREATE_TIMEOUT_S > float(queue.group(1))
    assert int(capacity.group(1)) == 3  # one per line a project can have (MAX_PIPELINES)


def test_three_lines_run_their_sandboxes_at_once_with_the_default_capacity(go_image, tmp_path):  # noqa: F811
    lines = ["main", "fast", "docs"]
    tasks = [make_task(f"task-{pid}", pipeline_id=None if pid == "main" else pid) for pid in lines]
    project = make_project(tmp_path, tasks)
    with runner(tmp_path, max_workspaces=None) as (url, token_file):
        events, watch = run_lines(project, url, token_file, lines, tasks)

    assert finished(events) == {f"task-{pid}": ("task:completed", pid) for pid in lines}
    assert sorted((line, d["passed"]) for e, d, line in events if e == "run:executed") == [
        ("docs", True), ("fast", True), ("main", True)]
    assert watch.peak == 3, f"the three sandboxes did not exist at once (peak {watch.peak})"
    assert not _sandboxes()


def test_with_capacity_one_the_second_line_waits_for_the_sandbox_and_still_passes(go_image, tmp_path):  # noqa: F811
    tasks = [make_task("task-main"), make_task("task-fast", pipeline_id="fast")]
    project = make_project(tmp_path, tasks)
    with runner(tmp_path, max_workspaces=1) as (url, token_file):
        events, watch = run_lines(project, url, token_file, ["main", "fast"], tasks)

    assert finished(events) == {"task-main": ("task:completed", "main"), "task-fast": ("task:completed", "fast")}
    assert sorted((line, d["passed"]) for e, d, line in events if e == "run:executed") == [("fast", True), ("main", True)]
    assert watch.peak == 1, f"more than one sandbox existed at once with capacity 1 (peak {watch.peak})"
    assert not _sandboxes()
