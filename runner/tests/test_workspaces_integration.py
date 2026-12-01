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
