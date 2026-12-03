"""Restart behaviour of the execution station against a real runner and a real database
(execution-station Task 27, AC12 second half, R10).

The backend and the runner each run as their own OS process, so "restart" is a real SIGKILL:

* backend killed while a sandbox is running: the new backend marks the task failed ("interrupted by
  restart", the existing rule) and the orphaned sandbox is gone within its TTL;
* runner killed while a command runs: the task fails with the execution station's ``error`` and the
  backend keeps serving; a restarted runner is usable again and no sandbox is left behind.

Needs Docker (Postgres container, alpine image); skipped without it, a failure when ``CI=true``.
``RUNNER_TTL_MARGIN_S`` is lowered so the TTL cleanup is waited for in seconds, not minutes.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from core.execution import templates
from tests.integration.conftest import _docker_unavailable_reason
from tests.integration.test_runner_client_real import IMAGE, RUNNER_DIR

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT = "demo"
TOTAL_TIMEOUT_S = 12
TTL_MARGIN_S = 5  # sandbox TTL = 12 + 5 = 17 s
SLEEP = ["sleep", "300"]  # outlives everything; ended by the exec timeout or the TTL


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _docker():
    import docker

    return docker.from_env()


def _sandboxes() -> list:
    return _docker().containers.list(all=True, filters={"label": "ala.runner=1"})


def _remove_sandboxes() -> None:
    """Sandboxes remove themselves (auto_remove): one may be gone between listing and removal."""
    import docker

    for c in _sandboxes():
        try:
            c.remove(force=True, v=True)
        except docker.errors.NotFound:
            pass
        except docker.errors.APIError as exc:
            if "already in progress" not in str(exc):
                raise


def _running() -> list:
    """Running sandboxes. (Sandboxes remove themselves, so never ask a listed container for more:
    it may be gone by then.)"""

    return _docker().containers.list(filters={"label": "ala.runner=1", "status": "running"})


def _until(predicate, timeout: float, what: str, interval: float = 0.25):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    pytest.fail(f"timed out after {timeout:.0f}s waiting for {what} (last: {last!r})", pytrace=False)


class Proc:
    def __init__(self, args: list[str], cwd: Path, env: dict[str, str]) -> None:
        self.p = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def kill(self) -> None:
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGKILL)
            self.p.wait(10)

    def log(self) -> str:
        if self.p.poll() is None:
            return "(still running)"
        return self.p.stdout.read().decode(errors="replace")[-3000:]


class World:
    """One Postgres, one runner and one backend process; each can be killed and started again."""

    def __init__(self, tmp: Path, db_url: str) -> None:
        self.tmp = tmp
        self.projects = tmp / "projects"
        (self.projects / PROJECT).mkdir(parents=True)
        (self.projects / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
        self.token_file = tmp / "token"
        self.db_url = db_url
        self.runner_port = _free_port()
        self.backend_port = _free_port()
        self.runner: Proc | None = None
        self.backend: Proc | None = None
        self.procs: list[Proc] = []

    # -- processes ---------------------------------------------------------

    def start_runner(self) -> None:
        env = {**os.environ, "RUNNER_TOKEN_FILE": str(self.token_file), "RUNNER_IMAGE_ALLOWLIST": IMAGE}
        self.runner = Proc([sys.executable, "-m", "uvicorn", "app:get_app", "--factory", "--host", "127.0.0.1",
                            "--port", str(self.runner_port)], RUNNER_DIR, env)
        self.procs.append(self.runner)

        def healthy() -> bool:
            try:
                h = {"Authorization": "Bearer " + self.token_file.read_text().strip()}
                return httpx.get(f"http://127.0.0.1:{self.runner_port}/health", headers=h, timeout=1).status_code == 200
            except (OSError, httpx.HTTPError):
                return False

        _until(healthy, 30, "the runner to be healthy")

    def start_backend(self) -> None:
        env = {
            **os.environ, "FORCE_MOCK": "true", "MOCK_LLM_DELAY": "0", "PIPELINE_ENGINE": "langgraph",
            "TASK_STORE": "db", "DATABASE_URL": self.db_url, "PIPELINE_CHECKPOINTER": "memory",
            "PROJECTS_DIR": str(self.projects), "RUNNER_MODE": "remote",
            "RUNNER_URL": f"http://127.0.0.1:{self.runner_port}", "RUNNER_TOKEN_FILE": str(self.token_file),
            "RUNNER_IMAGE_ALLOWLIST": IMAGE, "RUNNER_TTL_MARGIN_S": str(TTL_MARGIN_S),
        }
        env.pop("MOCK_RUN_FAIL_FIRST", None)
        self.backend = Proc([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
                             "--port", str(self.backend_port)], BACKEND_DIR, env)
        self.procs.append(self.backend)

        def healthy() -> bool:
            if self.backend.p.poll() is not None:
                pytest.fail("backend exited: " + self.backend.log(), pytrace=False)
            try:
                return httpx.get(self.url("/api/health"), timeout=1).status_code == 200
            except httpx.HTTPError:
                return False

        _until(healthy, 60, "the backend to be healthy")

    def stop_all(self) -> None:
        for p in self.procs:
            p.kill()
        _remove_sandboxes()

    # -- API ---------------------------------------------------------------

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.backend_port}{path}"

    def api(self, method: str, path: str, **kw) -> httpx.Response:
        return httpx.request(method, self.url(f"/api/projects/{PROJECT}{path}"), timeout=15, **kw)

    def configure(self) -> None:
        """Execution on with a command that outlives the test, a run seat behind SWE."""

        settings = {**templates.get_template("go").model_dump(), "enabled": True, "image": IMAGE, "env": {},
                    "commands": [{"argv": SLEEP, "required": True, "timeout_s": 300, "fail_on_output": False}],
                    "total_timeout_s": TOTAL_TIMEOUT_S, "suggest_allow": []}
        r = self.api("PUT", "/execution", json=settings)
        assert r.status_code == 200, r.text
        seat = {"display_name": "執行", "duty": "在沙盒執行", "kind": "run", "look": "visor", "id": "runner",
                "after": "swe"}
        r = self.api("POST", "/agents", json=seat)
        assert r.status_code == 201, r.text

    def dispatch(self, title: str) -> str:
        r = self.api("POST", "/tasks", json={"title": title, "approval": "none"})
        assert r.status_code == 201, r.text
        return r.json()["task"]["id"]

    def task(self, task_id: str) -> dict:
        return self.api("GET", f"/tasks/{task_id}").json()


@pytest.fixture
def world(tmp_path, migrated_db_sqlalchemy_url):
    reason = _docker_unavailable_reason()
    if reason:
        if os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}:
            pytest.fail(reason, pytrace=False)
        pytest.skip(reason)
    client = _docker()
    try:
        client.images.get(IMAGE)
    except Exception:  # noqa: BLE001
        client.images.pull(IMAGE)
    _remove_sandboxes()  # someone else's leftovers would make the checks below meaningless
    w = World(tmp_path, migrated_db_sqlalchemy_url)
    try:
        w.start_runner()
        w.start_backend()
        w.configure()
        yield w
    finally:
        w.stop_all()


def test_backend_restart_fails_the_task_and_the_orphaned_sandbox_expires(world):
    task_id = world.dispatch("restart while running")
    sandbox = _until(lambda: _running(), 60, "the sandbox to start")[0]
    assert len(_sandboxes()) == 1
    assert world.task(task_id)["task"]["status"] == "in_progress"

    world.backend.kill()  # a crash, not a shutdown: nobody gets to delete the workspace
    assert [c.id for c in _sandboxes()] == [sandbox.id]
    world.start_backend()

    # The existing rule for tasks in flight at a restart (plan D3 (1)).
    detail = _until(lambda: (d := world.task(task_id))["task"]["status"] == "failed" and d, 30, "the task to be failed")
    assert detail["runs"][0]["reason"] == "interrupted by restart"
    assert detail["runs"][0]["outcome"] == "failed"

    # The sandbox goes by itself, within TTL (+ the runner's grace); the runner is still healthy.
    _until(lambda: not _sandboxes(), TOTAL_TIMEOUT_S + TTL_MARGIN_S + 25, "the orphaned sandbox to expire")
    h = {"Authorization": "Bearer " + world.token_file.read_text().strip()}
    assert httpx.get(f"http://127.0.0.1:{world.runner_port}/health", headers=h, timeout=3).json()["docker"] is True

    # The restarted backend takes new work: the same station runs again (and times out on purpose).
    second = world.dispatch("after the restart")
    _until(lambda: _running(), 60, "a new sandbox")
    _until(lambda: world.task(second)["task"]["status"] in ("done", "failed"), 60, "the second task to finish")
    _until(lambda: not _sandboxes(), 30, "no sandbox left behind")


def test_runner_restart_during_a_command_ends_the_station_with_error(world):
    task_id = world.dispatch("runner dies")
    _until(lambda: _running(), 60, "the sandbox to start")
    time.sleep(1)  # the command is running inside it

    world.runner.kill()
    detail = _until(
        lambda: (d := world.task(task_id))["task"]["status"] == "failed" and d["runs"][0]["outcome"] == "failed" and d,
        40, "the task and its history run to be failed",
    )
    run = detail["runs"][0]
    assert run["reason"]
    runner_steps = [s for s in run["steps"] if s["station"] == "runner"]
    assert runner_steps and runner_steps[-1]["status"] == "error"
    assert detail["task"]["rework_count"] == 0  # an infrastructure error is not sent back to SWE
    assert httpx.get(world.url("/api/health"), timeout=3).json()["runner"]["mode"] == "remote"  # backend still serves

    # The old sandbox expires by itself; a restarted runner works, and the backend sees it again.
    world.start_runner()
    _until(lambda: not _sandboxes(), TOTAL_TIMEOUT_S + TTL_MARGIN_S + 25, "the orphaned sandbox to expire")
    _until(lambda: world.api("GET", "/execution").json()["runner"]["ok"] is True, 30, "the backend to see the runner")
    again = world.dispatch("runner is back")
    _until(lambda: _running(), 60, "a sandbox on the restarted runner")
    _until(lambda: world.task(again)["task"]["status"] in ("done", "failed"), 60, "the task to finish")
    _until(lambda: not _sandboxes(), 30, "no sandbox left behind")
