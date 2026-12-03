"""RemoteRunner against the real runner service in a subprocess (execution-station Task 12).

Needs Docker (skipped without it; fails when CI=true) and the runner's Python dependencies.
Uses alpine so it stays fast; the Go image is exercised in Task 19.
"""

from __future__ import annotations

import io
import os
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
import pytest

from core.execution.runner_client import RemoteRunner, RunnerRejected, RunnerUnavailable
from tests.integration.conftest import _docker_unavailable_reason

RUNNER_DIR = Path(__file__).resolve().parents[3] / "runner"
IMAGE = "alpine:3.20"
# Allowed by the runner but not present anywhere: the "image does not exist" case (AC5).
MISSING_IMAGE = "ala-missing-image:1"


def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, body in files.items():
            data = body.encode()
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture(scope="module")
def runner_service(tmp_path_factory):
    reason = _docker_unavailable_reason()
    if reason:
        if os.environ.get("CI", "").lower() == "true":
            pytest.fail(reason, pytrace=False)
        pytest.skip(reason)
    import docker

    client = docker.from_env()
    try:
        client.images.get(IMAGE)
    except docker.errors.ImageNotFound:
        client.images.pull(IMAGE)
    tmp = tmp_path_factory.mktemp("runner")
    token_file = tmp / "token"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "RUNNER_TOKEN_FILE": str(token_file), "RUNNER_IMAGE_ALLOWLIST": f"{IMAGE},{MISSING_IMAGE}"}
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
        for c in client.containers.list(all=True, filters={"label": "ala.runner=1"}):
            try:  # sandboxes remove themselves (auto_remove): it may be gone already
                c.remove(force=True, v=True)
            except docker.errors.NotFound:
                pass


def test_create_exec_delete_roundtrip(runner_service):
    url, token_file = runner_service
    r = RemoteRunner(url, token_file)
    ws = r.create(IMAGE, {"FOO": "bar"}, _tar({"hello.txt": "hi\n"}), ttl_s=60)
    try:
        ok = r.exec(ws, ["cat", "hello.txt"])
        assert (ok.exit_code, ok.output, ok.timed_out) == (0, "hi\n", False)
        assert r.exec(ws, ["sh", "-c", "echo $FOO"]).output == "bar\n"
        bad = r.exec(ws, ["sh", "-c", "echo boom; exit 3"])
        assert bad.exit_code == 3 and "boom" in bad.output
    finally:
        r.delete(ws)
    r.delete(ws)  # idempotent
    with pytest.raises(RunnerRejected):
        r.exec(ws, ["true"])


def test_timeout_reported(runner_service):
    url, token_file = runner_service
    r = RemoteRunner(url, token_file)
    ws = r.create(IMAGE, {}, _tar({}), ttl_s=60)
    try:
        res = r.exec(ws, ["sleep", "30"], timeout_s=1)
        assert res.timed_out and res.exit_code == -1
    finally:
        r.delete(ws)


def test_image_not_allowed_is_rejected(runner_service):
    url, token_file = runner_service
    with pytest.raises(RunnerRejected, match="allowlist"):
        RemoteRunner(url, token_file).create("ubuntu:22.04", {}, _tar({}))


def test_wrong_token_and_no_runner(runner_service, tmp_path):
    url, _ = runner_service
    bad = tmp_path / "bad"
    bad.write_text("wrong")
    with pytest.raises(RunnerUnavailable, match="token"):
        RemoteRunner(url, str(bad)).create(IMAGE, {}, _tar({}))
    with pytest.raises(RunnerUnavailable, match="連不上"):
        RemoteRunner("http://127.0.0.1:9", str(bad)).create(IMAGE, {}, _tar({}))
