"""Runner clients: error mapping (MockTransport) and FakeRunner (execution-station Task 12)."""

from __future__ import annotations

import json
import time

import httpx
import pytest

import config
from core.execution.runner_client import (
    ExecResult,
    FakeRunner,
    RemoteRunner,
    RunnerRejected,
    RunnerUnavailable,
    build_runner,
)


@pytest.fixture
def token_file(tmp_path):
    p = tmp_path / "token"
    p.write_text("tok\n")
    return str(p)


def remote(handler, token_file):
    return RemoteRunner("http://runner:8000", token_file, httpx.Client(transport=httpx.MockTransport(handler)))


def nd(*events):
    return httpx.Response(200, content="".join(json.dumps(e) + "\n" for e in events).encode(),
                          headers={"content-type": "application/x-ndjson"})


# ---- RemoteRunner (mocked transport) ----


def test_create_sends_bearer_spec_and_tar(token_file):
    seen = {}

    def h(req):
        seen["auth"] = req.headers["authorization"]
        seen["body"] = req.content
        return httpx.Response(201, json={"id": "abc"})

    assert remote(h, token_file).create("img", {"A": "1"}, b"TARDATA", ttl_s=99) == "abc"
    assert seen["auth"] == "Bearer tok"
    assert b"TARDATA" in seen["body"] and b'"ttl_s": 99' in seen["body"] and b'"image": "img"' in seen["body"]


@pytest.mark.parametrize("code,exc", [(401, RunnerUnavailable), (403, RunnerRejected), (404, RunnerRejected),
                                      (422, RunnerRejected), (413, RunnerRejected), (503, RunnerUnavailable),
                                      (500, RunnerUnavailable)])
def test_create_status_mapping(token_file, code, exc):
    r = remote(lambda req: httpx.Response(code, json={"detail": "nope"}), token_file)
    with pytest.raises(exc) as ei:
        r.create("img", {}, b"")
    if code == 401:
        assert "token" in str(ei.value)
    elif code != 401:
        assert "nope" in str(ei.value)


def test_connection_failure_is_unavailable(token_file):
    def h(req):
        raise httpx.ConnectError("boom")

    r = remote(h, token_file)
    for call in (lambda: r.create("i", {}, b""), lambda: r.exec("w", ["a"]), lambda: r.delete("w")):
        with pytest.raises(RunnerUnavailable, match="runner"):
            call()


def test_missing_or_empty_token_file(tmp_path):
    r = RemoteRunner("http://x", str(tmp_path / "nope"), httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200))))
    with pytest.raises(RunnerUnavailable, match="token"):
        r.create("i", {}, b"")
    empty = tmp_path / "e"
    empty.write_text("  \n")
    with pytest.raises(RunnerUnavailable, match="空"):
        RemoteRunner("http://x", str(empty)).create("i", {}, b"")


def test_no_url():
    with pytest.raises(RunnerUnavailable, match="RUNNER_URL"):
        RemoteRunner("", "/x")


def test_exec_parses_exited_event(token_file):
    def h(req):
        body = json.loads(req.content)
        assert body == {"argv": ["go", "build"], "timeout_s": 7, "max_output_bytes": 2048}
        return nd({"type": "started"}, {"type": "exited", "exit_code": 2, "duration_ms": 12,
                                         "timed_out": True, "truncated": True, "output": "out"})

    res = remote(h, token_file).exec("w1", ["go", "build"], timeout_s=7, max_output_bytes=2048)
    assert res == ExecResult(exit_code=2, output="out", duration_ms=12, timed_out=True, truncated=True)


def test_exec_error_event_and_truncated_stream(token_file):
    with pytest.raises(RunnerUnavailable, match="docker error"):
        remote(lambda r: nd({"type": "started"}, {"type": "error", "message": "docker error: x"}), token_file).exec("w", ["a"])
    with pytest.raises(RunnerUnavailable, match="中斷"):
        remote(lambda r: nd({"type": "started"}), token_file).exec("w", ["a"])


def test_exec_http_errors(token_file):
    with pytest.raises(RunnerRejected, match="workspace"):
        remote(lambda r: httpx.Response(404, json={"detail": "workspace not found"}), token_file).exec("w", ["a"])
    with pytest.raises(RunnerUnavailable):
        remote(lambda r: httpx.Response(401, json={"detail": "x"}), token_file).exec("w", ["a"])


def test_delete_idempotent_and_errors(token_file):
    remote(lambda r: httpx.Response(204), token_file).delete("w")
    remote(lambda r: httpx.Response(404), token_file).delete("w")
    with pytest.raises(RunnerUnavailable):
        remote(lambda r: httpx.Response(500), token_file).delete("w")


# ---- FakeRunner ----


def test_fake_default_all_pass_and_records():
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    ws = f.create("img", {"A": "1"}, b"tar", label="T1")
    assert f.exec(ws, ["go", "build"]).exit_code == 0
    assert f.live == {ws}
    f.delete(ws)
    assert f.live == set() and f.deleted == [ws]
    assert f.created[0]["image"] == "img" and f.execs == [(ws, ["go", "build"])]


def test_fake_fail_first_per_task_once():
    f = FakeRunner(fail_first=True, step_delay_ms=0)
    w1 = f.create("i", {}, b"", label="T1")
    first = f.exec(w1, ["gofmt"])
    assert first.exit_code != 0 and first.output
    assert f.exec(w1, ["go", "build"]).exit_code == 0  # only the first command fails
    w2 = f.create("i", {}, b"", label="T1")  # rework: second workspace of the same task
    assert f.exec(w2, ["gofmt"]).exit_code == 0
    w3 = f.create("i", {}, b"", label="T2")  # another task fails its first time again
    assert f.exec(w3, ["gofmt"]).exit_code != 0


def test_fake_fail_first_from_env(monkeypatch):
    monkeypatch.setenv("FAKE_RUNNER_FAIL_FIRST", "1")
    f = FakeRunner(step_delay_ms=0)
    assert f.exec(f.create("i", {}, b"", label="T"), ["x"]).exit_code != 0
    monkeypatch.delenv("FAKE_RUNNER_FAIL_FIRST")
    f2 = FakeRunner(step_delay_ms=0)
    assert f2.exec(f2.create("i", {}, b"", label="T"), ["x"]).exit_code == 0


def test_fake_respects_mock_step_delay(monkeypatch):
    monkeypatch.setenv("MOCK_STEP_DELAY_MS", "60")
    f = FakeRunner(fail_first=False)
    ws = f.create("i", {}, b"")
    t = time.perf_counter()
    f.exec(ws, ["x"])
    assert time.perf_counter() - t >= 0.05


def test_fake_exec_on_deleted_workspace_rejected():
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    ws = f.create("i", {}, b"")
    f.delete(ws)
    with pytest.raises(RunnerRejected):
        f.exec(ws, ["x"])


def test_fake_script_override():
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(3, "custom") if argv[0] == "bad" else None)
    ws = f.create("i", {}, b"")
    assert f.exec(ws, ["bad"]).output == "custom" and f.exec(ws, ["ok"]).exit_code == 0


def test_build_runner_by_mode(monkeypatch, token_file):
    monkeypatch.delenv("RUNNER_MODE", raising=False)
    assert build_runner() is None
    monkeypatch.setenv("RUNNER_MODE", "fake")
    assert isinstance(build_runner(), FakeRunner)
    monkeypatch.setenv("RUNNER_MODE", "remote")
    monkeypatch.setenv("RUNNER_URL", "http://runner:8000")
    monkeypatch.setenv("RUNNER_TOKEN_FILE", token_file)
    assert isinstance(build_runner(), RemoteRunner)
