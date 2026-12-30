"""Real session containers with the real Claude Code CLI; a scripted server stands in for the gateway and
Claude's API, so no key, no cost and no outside network. Needs Docker."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import tarfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import BUILTIN_IMAGES, create_app
from conftest import make_tar
from sessions import CLAUDE_IMAGE

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SMALL = "debian:bookworm-slim"
SERVER = "python:3.11-slim"


def script(*steps: dict) -> str:
    return "Do it. FAKE" + json.dumps({"steps": steps})


def bash(command: str, delay: float = 0) -> dict:
    return {"tools": [{"name": "Bash", "input": {"command": command}}], "delay_s": delay}


def helper(name: str, *steps: dict) -> dict:
    return {"name": "Agent", "input": {"description": name, "subagent_type": "general-purpose", "prompt": script(*steps)}}


class World:
    def __init__(self, docker_client, tmp_path):
        self.docker, self.space, self.token_path = docker_client, f"test-{uuid.uuid4().hex[:8]}", str(tmp_path / "token")
        self.gateway = self.start_gateway()
        self.start()

    def start_gateway(self):
        return self.docker.containers.run(
            SERVER, ["python", "/app/server.py", "8080"], detach=True, labels={"ala.gateway": self.space},
            volumes={str(ROOT / "tools" / "fake_claude"): {"bind": "/app", "mode": "ro"}})

    def start(self, **options):
        """The runner; a second call is a restart, for Docker and the token stay."""
        self.app = create_app(token_path=self.token_path, image_allowlist=[SMALL, *BUILTIN_IMAGES],
                              session_space=self.space, max_sessions=options.pop("max_sessions", 12), **options)
        self.client = TestClient(self.app, headers={"Authorization": f"Bearer {self.app.state.token}"})
        self.manager = self.app.state.sessions()

    def session(self, files=None) -> str:
        id = f"s-{uuid.uuid4().hex[:10]}"
        r = self.client.put(f"/v1/sessions/{id}", files={"files": ("p.tar", make_tar(files or {"a.txt": "a\n"}))})
        assert r.status_code == 201, r.text
        return id

    def turn(self, id, n, prompt, **more):
        body = {"image": SMALL, "prompt": prompt, "token": "t", "model": "claude-sonnet-5-6", "budget_usd": 1,
                "claude_session": str(uuid.uuid5(uuid.NAMESPACE_OID, id)), "resume": n > 1, "max_concurrent": 4,
                "max_total": 10, "timeout_s": 120, **more}
        return self.client.post(f"/v1/sessions/{id}/turns/{n}", json=body)

    def go(self, id, n, prompt, **more) -> list[dict]:
        r = self.turn(id, n, prompt, **more)
        assert r.status_code == 201, r.text
        return [json.loads(line) for line in self.output(id, n).splitlines()]

    def output(self, id, n, offset=0) -> bytes:
        r = self.client.get(f"/v1/sessions/{id}/turns/{n}/output", params={"offset": offset})
        assert r.status_code == 200, r.text
        return r.content

    def status(self, id, n) -> dict:
        return self.client.get(f"/v1/sessions/{id}/turns/{n}").json()

    def files(self, id) -> dict[str, str]:
        with tarfile.open(fileobj=io.BytesIO(self.client.get(f"/v1/sessions/{id}/files").content)) as tar:
            return {m.name: tar.extractfile(m).read().decode() for m in tar if m.isreg()}

    def left(self) -> list:
        f = {"label": f"ala.session.space={self.space}"}
        return [*self.docker.containers.list(all=True, filters=f), *self.docker.networks.list(filters=f), *self.docker.volumes.list(filters=f)]


@pytest.fixture(scope="module")
def images(docker_client):
    import docker

    for image in (SMALL, SERVER):
        try:
            docker_client.images.get(image)
        except docker.errors.ImageNotFound:
            docker_client.images.pull(image)
    try:
        docker_client.images.get(CLAUDE_IMAGE)
    except docker.errors.ImageNotFound:
        subprocess.run(["docker", "build", "-q", "-t", CLAUDE_IMAGE, str(ROOT / "runner/images/claude-cli")], check=True)


@pytest.fixture(scope="module")
def world(docker_client, images, tmp_path_factory):
    w = World(docker_client, tmp_path_factory.mktemp("runner"))
    yield w
    for id in w.client.get("/v1/sessions").json():
        w.client.delete(f"/v1/sessions/{id}")
    left = w.left()
    w.gateway.remove(force=True, v=True)
    assert left == []


def wait(what, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if value := what():
            return value
        time.sleep(0.2)
    raise AssertionError("timed out")


def test_a_team_works_and_the_next_turn_goes_on_with_the_same_session(world):
    id = world.session({"src/main.py": "print(1)\n"})
    events = world.go(id, 1, script({"tools": [helper("one", bash("echo 1 > one.txt")), helper("two", bash("echo 2 > two.txt"))]}, {"text": "waiting"}),
                      system="Answer in one word.")
    assert sum(e.get("subtype") == "task_started" for e in events) == 2
    # Nothing that goes round the limit of subagents, works after the turn, or needs the network.
    assert not {"Workflow", "CronCreate", "ScheduleWakeup", "EnterWorktree", "WebFetch", "WebSearch"} & set(events[0]["tools"])
    assert world.status(id, 1) == {"state": "exited", "exit_code": 0, "out_of_memory": False, "timed_out": False, "stderr": ""}
    assert world.files(id) == {"src/src/main.py": "print(1)\n", "src/one.txt": "1\n", "src/two.txt": "2\n"}
    assert not world.docker.networks.list(filters={"label": f"ala.session={id}"}) or world.manager.sweep() is None
    second = world.go(id, 2, script(bash("cat one.txt > three.txt")))
    assert second[-1]["session_id"] == events[-1]["session_id"] and world.files(id)["src/three.txt"] == "1\n"
    assert world.client.get(f"/v1/sessions/{id}/notes").status_code == 204
    world.go(id, 3, script(bash('echo "[]" > $HOME/notes.json')))
    assert world.client.get(f"/v1/sessions/{id}/notes").json() == []


def test_the_container_is_closed(world):
    id = world.session()
    probe = "; ".join([
        'echo "uid=$(id -u)"', 'grep -E "CapEff|NoNewPrivs" /proc/self/status', "touch /x 2>&1", "touch /opt/claude/x 2>&1",
        "ls /var/run/docker.sock 2>&1", "sleep 3",
    ])
    world.turn(id, 1, script(bash(f"({probe}) > probe.txt")))
    c = wait(lambda: world.docker.containers.list(filters={"label": f"ala.session={id}"}))[0]
    host, network = c.attrs["HostConfig"], world.docker.networks.list(filters={"label": f"ala.session={id}"})[0]
    assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"] and not host["Privileged"] and host["PidsLimit"] == 512
    assert host["Memory"] == host["MemorySwap"] == 2 * 1024**3 and not host["Binds"] and not c.attrs["NetworkSettings"]["Ports"]
    assert network.attrs["Internal"] and list(c.attrs["NetworkSettings"]["Networks"]) == [network.name]
    world.output(id, 1)
    seen = world.files(id)["src/probe.txt"]
    assert "uid=65534" in seen and "CapEff:\t0000000000000000" in seen and "NoNewPrivs:\t1" in seen
    assert seen.count("Read-only file system") == 2 and "No such file" in seen


def test_no_other_place_can_be_reached(world):
    """Not the internet, the host, another session, nor names outside."""

    def running(id):
        return wait(lambda: world.docker.containers.list(filters={"label": f"ala.session={id}"}))[0]

    def reach(container, *targets):
        test = 'for t in "$@"; do timeout 2 bash -c "exec 3<>/dev/tcp/${t%:*}/${t#*:}" 2>/dev/null && echo "$t"; done; true'
        return container.exec_run(["bash", "-c", test, "x", *targets], user="65534:65534").output.decode().split()

    listen = "perl -MIO::Socket::INET -e '$s=IO::Socket::INET->new(LocalPort=>9000,Listen=>5,ReuseAddr=>1); while($c=$s->accept){}'"
    other, id = world.session(), world.session()
    world.turn(other, 1, script(bash(f"timeout 25 {listen}")))
    world.turn(id, 1, script({"text": "x", "delay_s": 25}))
    there, here = running(other), running(id)
    wait(lambda: reach(there, "127.0.0.1:9000"))  # it does listen
    address = next(iter(there.attrs["NetworkSettings"]["Networks"].values()))["IPAddress"]
    subnet = next(iter(here.attrs["NetworkSettings"]["Networks"].values()))["IPAddress"].rsplit(".", 1)[0]
    with socket.create_server(("0.0.0.0", 0)) as host:  # something on the host that anybody could reach
        port = host.getsockname()[1]
        assert reach(here, "gateway:8080", "1.1.1.1:443", "example.com:443", f"{address}:9000", f"{subnet}.1:{port}",
                     f"172.17.0.1:{port}", f"host.docker.internal:{port}") == ["gateway:8080"]
    for s in (id, other):
        world.client.post(f"/v1/sessions/{s}/stop")


def test_reading_goes_on_where_it_stopped_also_after_a_restart_of_the_runner(world):
    id = world.session()
    world.turn(id, 1, script(*[bash(f"echo {i} >> n.txt", 0.6) for i in range(6)]))
    first = b""
    stream = world.manager.output(id, 1, 0)
    for chunk in stream:
        first += chunk
        if len(first) > 5000:
            break
    stream.close()
    world.start()  # a new runner: its start-up must not touch the session
    with world.client:
        rest = world.output(id, 1, len(first))
    whole = world.output(id, 1)
    assert first + rest == whole and whole.count(b"\n") > 10
    assert world.output(id, 1, len(whole)) == b"" and world.files(id)["src/n.txt"].split() == list("012345")


def test_stop_ends_the_work_and_leaves_the_files(world):
    id = world.session()
    world.turn(id, 1, script(bash("echo kept > kept.txt"), {"tools": [helper("slow", {"text": "x", "delay_s": 30})]}, {"text": "x", "delay_s": 30}))
    wait(lambda: b"task_started" in b"".join(world.docker.containers.list(filters={"label": f"ala.session={id}"})[0].logs(stream=True, follow=False)))
    t0 = time.time()
    assert world.client.post(f"/v1/sessions/{id}/stop").status_code == 204
    assert time.time() - t0 < 8
    status = world.status(id, 1)
    assert status["state"] == "exited" and status["exit_code"] == 143 and not status["timed_out"]
    assert world.files(id)["src/kept.txt"] == "kept\n"
    assert not world.docker.networks.list(filters={"label": f"ala.session={id}"})
    assert world.client.post(f"/v1/sessions/{id}/stop").status_code == 204  # again: fine


def test_the_time_limit_is_kept_by_the_runner(world):
    id = world.session()
    world.turn(id, 1, script({"text": "x", "delay_s": 60}), timeout_s=2)
    time.sleep(2.2)
    world.start()  # the limit survives a restart
    world.manager.sweep()
    assert world.status(id, 1)["timed_out"] and world.status(id, 1)["exit_code"] == 143


def test_the_limit_of_subagents_holds(world):
    id = world.session()
    team = {"tools": [helper(x, bash(f"touch made-$$-{x}")) for x in "abcd"]}
    world.go(id, 1, script(team, {"text": "waiting"}), max_total=3)
    world.go(id, 2, script(team, {"text": "waiting"}), max_total=3)  # the total is for the task, not for a turn
    assert sum(f.startswith("src/made-") for f in world.files(id)) == 3


def test_the_limits_at_once_and_of_depth_hold(world):
    id, deep = world.session(), world.session()
    team = {"tools": [helper(x, bash(f"touch made-{x}", 1)) for x in "abcd"]}
    world.go(id, 1, script(team, {"text": "waiting"}), max_concurrent=2)
    assert sum(f.startswith("src/made-") for f in world.files(id)) == 2
    world.go(deep, 1, script({"tools": [helper("outer", bash("touch outer"), {"tools": [helper("inner", bash("touch inner"))]})]}, {"text": "waiting"}))
    assert "src/outer" in world.files(deep) and "src/inner" not in world.files(deep)


def test_a_replaced_gateway_is_connected_again(world):
    id = world.session()
    world.turn(id, 1, script(bash("true", 3), bash("echo ok > ok.txt")))
    world.gateway.remove(force=True, v=True)
    world.gateway = world.start_gateway()
    world.manager.sweep()
    world.output(id, 1)
    assert world.files(id)["src/ok.txt"] == "ok\n"


def test_what_the_api_refuses(world):
    id = world.session()
    say = script({"text": "x", "delay_s": 5})
    assert world.client.put(f"/v1/sessions/{id}", files={"files": ("p.tar", make_tar({}))}).status_code == 409
    assert world.client.put("/v1/sessions/UP..", files={"files": ("p.tar", make_tar({}))}).status_code == 422
    assert world.turn(id, 2, say).status_code == 409  # not the next one
    assert world.turn("nobody", 1, say).status_code == 404
    assert world.turn(id, 1, say, image="evil:1").status_code == 403
    assert world.turn(id, 1, say, model="--dangerous").status_code == 422
    assert world.turn(id, 1, say, env={"MY_TOKEN": "x"}).status_code == 422
    assert world.turn(id, 1, say).status_code == 201
    assert world.turn(id, 2, say).status_code == 409  # one turn at a time
    world.manager.max_running = 1
    try:
        assert world.turn(world.session(), 1, say).status_code == 503
    finally:
        world.manager.max_running = 12
    assert world.client.get(f"/v1/sessions/{id}/turns/9").status_code == 404
    assert TestClient(world.app).get("/v1/sessions").status_code == 401


def test_the_cli_works_in_the_image_of_every_language(world):
    import docker

    def try_one(image: str) -> str | None:
        try:
            world.docker.images.get(image)
        except docker.errors.ImageNotFound:
            if image.startswith("ala-"):  # built by the execution tests or by compose.runner.yml
                return None
            world.docker.images.pull(image)
        id = world.session()
        world.go(id, 1, script({"tools": [helper("one", bash("echo 1 > one.txt"))]}, {"text": "waiting"}), image=image)
        assert world.files(id).get("src/one.txt") == "1\n", (image, world.status(id, 1))
        world.client.delete(f"/v1/sessions/{id}")
        return image

    with ThreadPoolExecutor(3) as pool:
        tried = [i for i in pool.map(try_one, BUILTIN_IMAGES) if i]
    if os.environ.get("ALL_SANDBOX_IMAGES"):
        assert tried == BUILTIN_IMAGES
