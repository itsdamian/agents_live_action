"""AC6 — what a sandboxed command can and cannot do (spec R6, plan E7).

Every test runs a real command inside a real sandbox container through the runner API.
Needs a Docker daemon (skipped locally without one, a failure when CI=true).
"""
import time

import pytest
from fastapi.testclient import TestClient

from app import create_app
from conftest import IMAGE, create_ws, make_tar, run

pytestmark = pytest.mark.integration


@pytest.fixture
def ws(real_app):
    app, client = real_app
    return client, create_ws(client, make_tar({"hello.txt": "hi\n"}), ttl_s=120).json()["id"]


def sh(client, ws_id, script, **kw):
    ev = run(client, ws_id, ["sh", "-c", script], **kw)
    assert ev[-1]["type"] == "exited", ev
    return ev[-1]


# ---- network ---------------------------------------------------------------
def test_no_network(ws):
    client, wid = ws
    # `--network none`: no routes at all, and no address on any interface except loopback
    # (the kernel may still list unconfigured tunnel devices such as gre0/sit0)
    route = sh(client, wid, "cat /proc/net/route")["output"].strip().splitlines()
    assert len(route) == 1, route  # header line only
    addrs = sh(client, wid, "ip -o -4 addr show")["output"].strip().splitlines()
    assert all(" lo " in line for line in addrs), addrs
    for cmd in ("wget -q -T 3 -O- http://1.1.1.1", "wget -q -T 3 -O- http://example.com",
                "nslookup example.com 8.8.8.8"):
        y = sh(client, wid, cmd, timeout_s=15)
        assert y["exit_code"] != 0, cmd


# ---- filesystem ------------------------------------------------------------
@pytest.mark.parametrize("path", ["/etc/x", "/opt/x", "/usr/x", "/bin/x", "/x", "/workspace/x", "/proc/x"])
def test_cannot_write_outside_the_workspace(ws, path):
    client, wid = ws
    assert sh(client, wid, f"echo x > {path}")["exit_code"] != 0


def test_can_write_workspace_src_and_tmp_only(ws):
    client, wid = ws
    assert sh(client, wid, "echo x > w.txt && echo y > /tmp/t.txt")["exit_code"] == 0
    assert sh(client, wid, "cat w.txt /tmp/t.txt")["output"] == "x\ny\n"


def test_tmp_allows_exec_but_nothing_else_changed(ws):
    # go test and Maven run binaries from /tmp, so it must be executable (plan E7).
    client, wid = ws
    x = sh(client, wid, "printf '#!/bin/sh\\necho ran\\n' > /tmp/t && chmod +x /tmp/t && /tmp/t")
    assert x["exit_code"] == 0 and x["output"] == "ran\n"
    # still no setuid escalation from it and still not writable outside /tmp and the workspace
    assert sh(client, wid, "echo x > /etc/x")["exit_code"] != 0
    assert sh(client, wid, "id -u")["output"] == "65534\n"


def test_tmp_is_size_limited(ws):
    client, wid = ws
    # /tmp is a 256 MB tmpfs (counts against the memory limit); filling it must fail, not grow
    x = sh(client, wid, "dd if=/dev/zero of=/tmp/big bs=1M count=400 2>&1; echo rc=$?", timeout_s=60)
    assert "No space left" in x["output"] or "rc=1" in x["output"]


def test_host_and_docker_are_not_reachable(ws):
    client, wid = ws
    assert sh(client, wid, "ls /var/run/docker.sock")["exit_code"] != 0
    assert sh(client, wid, "ls /Users /host /mnt/host")["exit_code"] != 0


# ---- privileges ------------------------------------------------------------
def test_not_root(ws):
    client, wid = ws
    assert sh(client, wid, "id -u")["output"].strip() == "65534"
    assert sh(client, wid, "id -g")["output"].strip() == "65534"
    # what a root check would do: act as root
    assert sh(client, wid, "[ \"$(id -u)\" = 0 ]")["exit_code"] != 0
    assert sh(client, wid, "chown 0:0 hello.txt")["exit_code"] != 0
    assert sh(client, wid, "su root -c id")["exit_code"] != 0


def test_no_capabilities_and_no_new_privileges(ws):
    client, wid = ws
    status = sh(client, wid, "cat /proc/self/status")["output"]
    kv = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    for cap in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        assert int(kv[cap], 16) == 0, f"{cap}={kv[cap]}"
    assert kv["NoNewPrivs"].strip() == "1"
    assert sh(client, wid, "mount -t tmpfs none /tmp")["exit_code"] != 0


# ---- resource limits -------------------------------------------------------
def test_cgroup_limits_are_applied(ws):
    client, wid = ws
    mem = sh(client, wid, "cat /sys/fs/cgroup/memory.max")["output"].strip()
    pids = sh(client, wid, "cat /sys/fs/cgroup/pids.max")["output"].strip()
    assert int(mem) == 1024**3 and int(pids) == 256
    cpu = sh(client, wid, "cat /sys/fs/cgroup/cpu.max")["output"].split()
    assert int(cpu[0]) / int(cpu[1]) == pytest.approx(1.0, abs=0.01)


def test_memory_hog_is_stopped(ws, docker_client):
    client, wid = ws
    # build a ~1.6 GB shell variable: well over the 1 GB limit, and swap is disabled
    x = sh(client, wid, "x=$(head -c 1600000000 /dev/zero | tr '\\0' a); echo survived", timeout_s=90)
    assert "survived" not in x["output"]
    assert x["exit_code"] != 0  # OOM-killed (137) or aborted
    assert x["timed_out"] is False


def test_fork_bomb_is_capped_by_the_pids_limit(ws):
    client, wid = ws
    script = ("ok=0; i=0; while [ $i -lt 600 ]; do "
              "if (sleep 25 &) 2>/dev/null; then ok=$((ok+1)); fi; i=$((i+1)); done; echo ok=$ok")
    x = sh(client, wid, script, timeout_s=60)
    n = int(x["output"].rsplit("ok=", 1)[1].split()[0])
    assert 0 < n < 600, x["output"]
    assert n <= 256  # never more than pids.max


def test_busy_loop_times_out_and_is_force_stopped(real_app, docker_client):
    app, client = real_app
    wid = create_ws(client).json()["id"]
    t0 = time.time()
    x = run(client, wid, ["sh", "-c", "while :; do :; done"], timeout_s=2)[-1]
    assert x["timed_out"] is True and x["exit_code"] == -1
    assert time.time() - t0 < 10
    end = time.time() + 15
    while time.time() < end and docker_client.containers.list(all=True, filters={"name": f"ala-ws-{wid}"}):
        time.sleep(0.3)
    assert docker_client.containers.list(all=True, filters={"name": f"ala-ws-{wid}"}) == []


# ---- secrets ---------------------------------------------------------------
def test_sandbox_environment_has_no_secrets(tmp_path, docker_client, monkeypatch):
    # the runner itself holds secrets in its own environment ...
    monkeypatch.setenv("FAKE_SECRET_KEY", "s3cr3t-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-leak")
    monkeypatch.setenv("RUNNER_TOKEN_FILE", str(tmp_path / "t"))
    app = create_app(token_path=str(tmp_path / "t"), image_allowlist=[IMAGE])
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        wid = create_ws(client, env={"GOPROXY": "off"}).json()["id"]
        env = sh(client, wid, "env")["output"]
        pid1 = sh(client, wid, "cat /proc/1/environ | tr '\\0' '\\n'")["output"]
        for text in (env, pid1):
            assert "s3cr3t-value" not in text and "sk-ant-should-not-leak" not in text
            assert app.state.token not in text
            assert "KEY=" not in text and "TOKEN=" not in text and "SECRET=" not in text
        assert "GOPROXY=off" in env  # only what the spec asked for
        client.delete(f"/v1/workspaces/{wid}")


def test_runner_token_file_is_not_visible_in_the_sandbox(ws):
    client, wid = ws
    assert sh(client, wid, "ls /run/runner-secret")["exit_code"] != 0


# ---- cleanup ---------------------------------------------------------------
def test_nothing_is_left_after_the_workspace_is_deleted(real_app, docker_client):
    app, client = real_app
    wid = create_ws(client).json()["id"]
    c = docker_client.containers.get(f"ala-ws-{wid}")
    vol = [m["Name"] for m in c.attrs["Mounts"] if m["Type"] == "volume"][0]
    run(client, wid, ["sh", "-c", "echo data > leftover.txt"])
    assert client.delete(f"/v1/workspaces/{wid}").status_code == 204
    end = time.time() + 15
    while time.time() < end:
        left_c = docker_client.containers.list(all=True, filters={"name": f"ala-ws-{wid}"})
        left_v = [v for v in docker_client.volumes.list() if v.name == vol]
        if not left_c and not left_v:
            break
        time.sleep(0.3)
    assert left_c == [] and left_v == []  # `docker ps -a` and the workspace volume are both gone
