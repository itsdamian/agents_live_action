"""Needs a Docker daemon (skipped locally without one, a failure when CI=true)."""
import time

import pytest
from fastapi.testclient import TestClient

from app import create_app
from conftest import IMAGE, create_ws, make_tar

pytestmark = pytest.mark.integration


def container_of(docker_client, ws_id):
    return docker_client.containers.get(f"ala-ws-{ws_id}")


def gone(docker_client, name, timeout=15):
    import docker.errors

    end = time.time() + timeout
    while time.time() < end:
        try:
            docker_client.containers.get(name)
        except docker.errors.NotFound:
            return True
        time.sleep(0.3)
    return False


def volume_gone(docker_client, name, timeout=10):
    import docker.errors

    end = time.time() + timeout
    while time.time() < end:
        try:
            docker_client.volumes.get(name)
        except docker.errors.NotFound:
            return True
        time.sleep(0.3)
    return False


def sh(c, cmd):
    r = c.exec_run(["sh", "-c", cmd], user="65534:65534", workdir="/workspace/src")
    return r.exit_code, r.output.decode().strip()


def test_create_applies_the_hard_coded_container_parameters(real_app, docker_client):
    app, client = real_app
    r = create_ws(client, env={"GOPROXY": "off"}, ttl_s=60)
    assert r.status_code == 201, r.text
    ws_id = r.json()["id"]
    c = container_of(docker_client, ws_id)
    c.reload()
    h, cfg = c.attrs["HostConfig"], c.attrs["Config"]
    assert h["NetworkMode"] == "none"
    assert cfg["User"] == "65534:65534"
    assert h["ReadonlyRootfs"] is True
    assert h["CapDrop"] == ["ALL"]
    assert "no-new-privileges" in "".join(h["SecurityOpt"])
    assert h["Memory"] == 1024**3 and h["MemorySwap"] == 1024**3
    assert h["NanoCpus"] == 10**9
    assert h["PidsLimit"] == 256
    assert h["AutoRemove"] is True
    assert h["Tmpfs"]["/tmp"].startswith("size=256m")
    assert cfg["WorkingDir"] == "/workspace/src"
    assert cfg["Labels"]["ala.runner"] == "1" and cfg["Labels"]["ala.workspace"] == ws_id
    assert cfg["Entrypoint"] == ["sleep"] and cfg["Cmd"] == ["60"]
    assert [m["Type"] for m in c.attrs["Mounts"] if m["Destination"] == "/workspace"] == ["volume"]
    # only the spec's env (plus the image's own PATH-style defaults), no runner/host variables
    env = dict(e.split("=", 1) for e in cfg["Env"])
    assert env["GOPROXY"] == "off"
    assert not any(k.endswith(("_KEY", "_TOKEN", "_SECRET")) for k in env)


def test_files_land_in_workspace_src_and_are_writable_by_65534(real_app, docker_client):
    app, client = real_app
    ws_id = create_ws(client, make_tar({"hello.txt": "hi\n", "d/n.txt": "n"})).json()["id"]
    c = container_of(docker_client, ws_id)
    assert sh(c, "cat hello.txt d/n.txt") == (0, "hi\nn")
    assert sh(c, "id -u")[1] == "65534"
    assert sh(c, "echo x > w.txt && mkdir d/new && echo y > hello.txt")[0] == 0
    assert sh(c, "echo x > /etc/x")[0] != 0


def test_image_outside_allowlist_is_rejected_and_nothing_is_created(real_app, docker_client):
    app, client = real_app
    before = len(docker_client.containers.list(all=True, filters={"label": "ala.runner=1"}))
    assert create_ws(client, image="alpine:3.19").status_code == 403
    assert len(docker_client.containers.list(all=True, filters={"label": "ala.runner=1"})) == before


def test_missing_image_is_a_404_not_a_crash(tmp_path, docker_client):
    app = create_app(token_path=str(tmp_path / "t"), image_allowlist=["ala-nonexistent/none:0"])
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        assert create_ws(client, image="ala-nonexistent/none:0").status_code == 404


def test_delete_removes_container_and_volume(real_app, docker_client):
    app, client = real_app
    ws_id = create_ws(client).json()["id"]
    c = container_of(docker_client, ws_id)
    vol = [m["Name"] for m in c.attrs["Mounts"] if m["Type"] == "volume"][0]
    assert client.delete(f"/v1/workspaces/{ws_id}").status_code == 204
    assert gone(docker_client, f"ala-ws-{ws_id}")
    assert volume_gone(docker_client, vol)
    assert client.delete(f"/v1/workspaces/{ws_id}").status_code == 204  # idempotent


def test_runner_restart_removes_leftover_sandboxes(real_app, docker_client, tmp_path):
    app, client = real_app
    ids = [create_ws(client).json()["id"] for _ in range(2)]
    # a "restarted" runner: new app, lifespan runs the start-up cleanup
    app2 = create_app(token_path=str(tmp_path / "token"), image_allowlist=[IMAGE])
    with TestClient(app2):
        pass
    for i in ids:
        assert gone(docker_client, f"ala-ws-{i}")
    assert docker_client.containers.list(all=True, filters={"label": "ala.runner=1"}) == []


def test_ttl_expiry_removes_the_container_by_itself(real_app, docker_client):
    app, client = real_app
    ws_id = create_ws(client, ttl_s=5).json()["id"]
    assert container_of(docker_client, ws_id)
    assert gone(docker_client, f"ala-ws-{ws_id}", timeout=20)


def test_failed_start_leaves_nothing_behind(real_app, docker_client):
    app, client = real_app
    import docker.errors

    from sandbox import SandboxManager

    class BreakingContainers:
        """Creates a real container, then makes put_archive fail (the client's own
        `.containers` property builds a fresh collection per access, so wrap the client)."""

        def __init__(self, real): self.real = real
        def create(self, **kw):
            c = self.real.create(**kw)
            c.put_archive = lambda *a, **k: (_ for _ in ()).throw(docker.errors.APIError("boom"))
            return c
        def __getattr__(self, n): return getattr(self.real, n)

    class Client:
        def __init__(self, real): self.real, self.containers = real, BreakingContainers(real.containers)
        def __getattr__(self, n): return getattr(self.real, n)

    app.state.sandbox = SandboxManager(Client(docker_client), [IMAGE])
    assert create_ws(client).status_code == 503
    assert docker_client.containers.list(all=True, filters={"label": "ala.runner=1"}) == []


# ---- Task 4: exec -----------------------------------------------------------
import json  # noqa: E402
import threading  # noqa: E402


def run(client, ws_id, argv, timeout_s=30, **kw):
    """POST exec and return the list of NDJSON events."""
    with client.stream("POST", f"/v1/workspaces/{ws_id}/exec",
                       json={"argv": argv, "timeout_s": timeout_s, **kw}) as r:
        assert r.status_code == 200, r.read()
        assert r.headers["content-type"].startswith("application/x-ndjson")
        return [json.loads(line) for line in r.iter_lines() if line]


def test_exec_streams_started_then_exited(real_app, docker_client):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    ev = run(client, ws, ["cat", "hello.txt"])
    assert [e["type"] for e in ev] == ["started", "exited"]
    x = ev[1]
    assert x["exit_code"] == 0 and x["output"] == "hi\n"
    assert x["timed_out"] is False and x["truncated"] is False and x["duration_ms"] >= 0


def test_exec_reports_exit_code_and_merges_stderr(real_app):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    x = run(client, ws, ["sh", "-c", "echo out; echo err >&2; exit 3"])[-1]
    assert x["exit_code"] == 3
    assert "out" in x["output"] and "err" in x["output"]


def test_exec_runs_argv_without_a_shell(real_app):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    x = run(client, ws, ["echo", "$HOME; id -u && `whoami`"])[-1]
    assert x["output"].strip() == "$HOME; id -u && `whoami`"


def test_exec_runs_as_65534_in_workspace_src(real_app):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    assert run(client, ws, ["id", "-u"])[-1]["output"].strip() == "65534"
    assert run(client, ws, ["pwd"])[-1]["output"].strip() == "/workspace/src"


def test_exec_missing_executable_is_127_not_an_error(real_app):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    x = run(client, ws, ["definitely-not-a-command"])[-1]
    assert x["type"] == "exited" and x["exit_code"] == 127
    assert "not found" in x["output"]


def test_exec_unknown_workspace_is_404(real_app):
    app, client = real_app
    r = client.post("/v1/workspaces/" + "0" * 32 + "/exec", json={"argv": ["ls"]})
    assert r.status_code == 404


def test_exec_timeout_kills_the_container(real_app, docker_client):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    t0 = time.time()
    x = run(client, ws, ["sleep", "60"], timeout_s=2)[-1]
    elapsed = time.time() - t0
    assert x["timed_out"] is True and x["exit_code"] == -1
    assert elapsed < 10, elapsed
    assert gone(docker_client, f"ala-ws-{ws}")
    # later commands on that workspace cannot run
    assert client.post(f"/v1/workspaces/{ws}/exec", json={"argv": ["ls"]}).status_code == 404


def test_exec_truncates_huge_output_keeping_head_and_tail(real_app):
    app, client = real_app
    ws = create_ws(client).json()["id"]
    script = "echo START; head -c 400000 /dev/zero | tr '\\0' 'a'; echo; echo END"
    x = run(client, ws, ["sh", "-c", script], max_output_bytes=100_000)[-1]
    assert x["truncated"] is True and x["exit_code"] == 0
    assert x["output"].startswith("START") and x["output"].rstrip().endswith("END")
    assert "[truncated" in x["output"]
    assert len(x["output"].encode()) < 100_000 + 200


def test_third_workspace_waits_for_a_free_slot(real_app, docker_client):
    app, client = real_app  # RUNNER_MAX_WORKSPACES defaults to 2
    first = create_ws(client).json()["id"]
    create_ws(client)
    result = {}

    def third():
        result["r"] = create_ws(client)

    t = threading.Thread(target=third)
    t.start()
    t.join(timeout=2)
    assert t.is_alive(), "third workspace should be queued, not rejected or created"
    assert len(docker_client.containers.list(filters={"label": "ala.runner=1"})) == 2
    assert client.delete(f"/v1/workspaces/{first}").status_code == 204
    t.join(timeout=15)
    assert not t.is_alive() and result["r"].status_code == 201


def test_slot_is_freed_by_ttl_expiry_without_a_delete(tmp_path, docker_client):
    app = create_app(token_path=str(tmp_path / "t"), image_allowlist=[IMAGE], max_workspaces=1)
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        create_ws(client, ttl_s=5)  # never deleted
        t0 = time.time()
        r = create_ws(client, ttl_s=5)  # waits for the first one's ttl + grace
        assert r.status_code == 201 and time.time() - t0 < 30
        client.delete(f"/v1/workspaces/{r.json()['id']}")


def test_queue_wait_times_out_with_503(tmp_path, docker_client):
    app = create_app(token_path=str(tmp_path / "t"), image_allowlist=[IMAGE],
                     max_workspaces=1, queue_timeout_s=1)
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        first = create_ws(client).json()["id"]
        assert create_ws(client).status_code == 503
        client.delete(f"/v1/workspaces/{first}")


def test_timeout_frees_the_slot(tmp_path, docker_client):
    app = create_app(token_path=str(tmp_path / "t"), image_allowlist=[IMAGE], max_workspaces=1)
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        ws = create_ws(client).json()["id"]
        assert run(client, ws, ["sleep", "60"], timeout_s=1)[-1]["timed_out"] is True
        r = create_ws(client)  # would block if the slot had leaked
        assert r.status_code == 201
        client.delete(f"/v1/workspaces/{r.json()['id']}")
