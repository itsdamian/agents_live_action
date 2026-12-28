"""A new workspace replaces the one its owner still has. No Docker needed."""
import io
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from sandbox import BadRequest, Busy, SandboxManager


class Containers:
    """Just enough of the Docker SDK: containers by name, removed or running."""

    def __init__(self):
        self.live, self.api = {}, None
        self.images = self
        self.containers = self

    def get(self, name):
        import docker.errors as de

        if name.startswith("ala-ws-"):
            if name not in self.live:
                raise de.NotFound(name)
            return self.live[name]
        return name

    def create(self, name, **kwargs):
        live = self.live

        class Container:
            def put_archive(self, *a): ...
            def start(self): ...

            def remove(self, **kw):
                live.pop(name, None)

        live[name] = Container()
        return live[name]


def tar():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w"):
        pass
    return buf.getvalue()


@pytest.fixture
def docker_():
    return Containers()


def manager(docker_, places=1):
    return SandboxManager(docker_, ["img"], max_workspaces=places, queue_timeout_s=0.1)


def test_the_owner_gets_its_place_back(docker_):
    m = manager(docker_)
    old = m.create("img", {}, 60, tar(), "p/t/runner")
    new = m.create("img", {}, 60, tar(), "p/t/runner")  # with one place this would time out
    assert list(docker_.live) == [f"ala-ws-{new}"] and old != new
    m.delete(old)  # a late delete of the old one frees nothing twice
    with pytest.raises(Busy):
        m.create("img", {}, 60, tar(), "p/other/runner")
    m.delete(new)
    assert m._owners == {} and m._held == {}
    m.delete(m.create("img", {}, 60, tar(), "p/other/runner"))


def test_others_are_left_alone(docker_):
    m = manager(docker_, places=4)
    for owner in ("p/t/a", "p/t/b", None, None):
        m.create("img", {}, 60, tar(), owner)
    assert len(docker_.live) == 4


@pytest.mark.parametrize("owner", ["", 7, ["x"], "x" * 301])
def test_a_bad_owner_is_refused(docker_, owner):
    with pytest.raises(BadRequest):
        manager(docker_).create("img", {}, 60, tar(), owner)


def test_an_earlier_request_still_waiting_for_a_place_gives_up(docker_):
    m = SandboxManager(docker_, ["img"], max_workspaces=1, queue_timeout_s=5)
    other = m.create("img", {}, 60, tar(), "p/other/runner")
    with ThreadPoolExecutor() as pool:
        first = pool.submit(m.create, "img", {}, 60, tar(), "p/t/runner")
        time.sleep(0.1)
        second = pool.submit(m.create, "img", {}, 60, tar(), "p/t/runner")
        time.sleep(0.1)
        m.delete(other)
        new = second.result(5)
        with pytest.raises(Busy):
            first.result(5)
    assert list(docker_.live) == [f"ala-ws-{new}"] and m._asking == {}
    m.delete(new)
    m.delete(m.create("img", {}, 60, tar()))  # the place is free again


def test_an_earlier_request_that_was_starting_its_container_is_undone(docker_, monkeypatch):
    m, start = manager(docker_, places=2), threading.Event()
    make = m._create_locked_slot

    def slow(*args):
        if not start.is_set():
            start.set()
            time.sleep(0.3)
        return make(*args)

    monkeypatch.setattr(m, "_create_locked_slot", slow)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(m.create, "img", {}, 60, tar(), "p/t/runner")
        assert start.wait(5)
        new = m.create("img", {}, 60, tar(), "p/t/runner")
        with pytest.raises(Busy):
            first.result(5)
    assert list(docker_.live) == [f"ala-ws-{new}"] and list(m._held) == [new] and m._owners == {"p/t/runner": new}


def test_a_left_behind_workspace_that_can_not_be_removed_is_no_obstacle(docker_, monkeypatch):
    import docker.errors as de

    m = manager(docker_)
    m.create("img", {}, 60, tar(), "p/t/runner")

    def broken(container):
        raise de.APIError("docker is busy")

    monkeypatch.setattr(m, "_force_remove", broken)
    new = m.create("img", {}, 60, tar(), "p/t/runner")
    assert list(m._held) == [new] and m._owners == {"p/t/runner": new}
