"""Task 36: importing code as a new project, over REST. In-memory repositories, no network."""

from __future__ import annotations

import io
import tarfile
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from core.runtime import FactoryRuntime
from core.stores.memory import (
    InMemoryImportRepository,
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app
from tests.stores.contract_imports import ImportRepositoryContract, record

SHA = "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d"


class TestInMemoryImports(ImportRepositoryContract):
    @pytest.fixture
    def imports(self):
        return InMemoryImportRepository()


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.projects_dir = tmp_path / "projects"
        self.root = tmp_path / "import-src"
        demo = self.root / "demo"
        (demo / "docs").mkdir(parents=True)
        (demo / "README.md").write_text("# demo", encoding="utf-8")
        (demo / ".env").write_text("KEY=x", encoding="utf-8")
        (demo / "tasks.yaml").write_text(
            "tasks:\n  - {id: evil, title: t, description: d, priority: critical, status: pending}\n", encoding="utf-8")
        (demo / "docs" / "TODO.md").write_text("- [ ] evil todo\n", encoding="utf-8")
        monkeypatch.setenv("IMPORT_ROOT", str(self.root))
        self.tasks, self.runs, self.imports = InMemoryTaskRepository(), InMemoryRunRepository(), InMemoryImportRepository()
        self.projects = InMemoryProjectRepository(self.tasks, self.runs)
        self.app = create_app(projects_dir=str(self.projects_dir))
        self.app.state.runtime = self.runtime = FactoryRuntime(
            projects_dir=self.projects_dir, task_store="db", task_repo=self.tasks, run_repo=self.runs,
            project_repo=self.projects, lineup_repo=InMemoryLineupRepository(self.projects), import_repo=self.imports)
        self.events = []

        async def record_event(event, data):
            self.events.append((event, data))

        self.runtime.ws_manager.broadcast_all = record_event

    def leftovers(self):
        return [p.name for p in self.projects_dir.iterdir() if p.name.startswith(".")]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def local(project_id="shop", path="demo"):
    return {"project_id": project_id, "source": {"type": "local", "path": path}}


def github(project_id="shop", **over):
    return {"project_id": project_id, "source": {"type": "github", "url": "https://github.com/o/r", **over}}


def finish(client, response):
    assert response.status_code == 202, response.text
    url = f"/api/imports/{response.json()['import_id']}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body = client.get(url).json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError(body)


def test_a_local_folder_becomes_a_project_with_an_empty_queue(world):
    with TestClient(world.app) as client:
        assert client.get("/api/imports/local-dirs").json() == {"enabled": True, "dirs": ["demo"]}
        body = finish(client, client.post("/api/imports", json=local()))
        assert body == {"status": "done", "project_id": "shop",
                        "stats": {"files": 3, "bytes": body["stats"]["bytes"], "skipped": {"excluded": 1}}}
        assert [p["id"] for p in client.get("/api/projects").json()["projects"]] == ["shop"]
        detail = client.get("/api/projects/shop").json()
        assert detail["task_count"] == 0 and detail["pipeline"]["queue_size"] == 0
        # its own work still runs
        assert client.post("/api/projects/shop/tasks", json={"title": "x"}).status_code in (200, 201)
    project = world.projects_dir / "shop"
    assert (project / "source" / "README.md").is_file() and not (project / "source" / ".env").exists()
    assert (project / "tasks.yaml").read_text(encoding="utf-8") == "tasks: []\n"
    assert world.projects.sources["shop"] == {"type": "local", "path": "demo"}
    assert world.leftovers() == []
    mine = [d for e, d in world.events if e == "import:progress"]
    assert [d["status"] for d in mine] == ["queued", "copying", "done"] and mine[-1]["stats"]["files"] == 3


def test_a_github_repository(world):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": SHA}) as tar:
        info = tarfile.TarInfo("r-main/README.md")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    with TestClient(world.app) as client:
        world.runtime.imports.transport = httpx.MockTransport(
            lambda r: httpx.Response(200, stream=httpx.ByteStream(data.getvalue())))
        assert finish(client, client.post("/api/imports", json=github(ref="main")))["stats"]["sha"] == SHA
    assert (world.projects_dir / "shop" / "source" / "README.md").read_text(encoding="utf-8") == "hi"
    assert sorted(p.name for p in (world.projects_dir / "shop").iterdir() if p.is_file()) == ["tasks.yaml"]
    assert world.projects.sources["shop"] == {
        "type": "github", "url": "https://github.com/o/r", "ref": "main", "sha": SHA}


def test_a_failed_import_leaves_nothing_and_the_id_is_free_again(world):
    (world.root / "empty").mkdir()
    with TestClient(world.app) as client:
        world.runtime.imports.transport = httpx.MockTransport(lambda r: httpx.Response(404))
        body = finish(client, client.post("/api/imports", json=github(ref="main")))
        assert body["status"] == "failed" and "公開" in body["error"]
        assert "沒有" in finish(client, client.post("/api/imports", json=local(path="empty")))["error"]
        assert list(world.projects_dir.iterdir()) == []
        assert finish(client, client.post("/api/imports", json=local()))["status"] == "done"


def test_an_unexpected_error_is_not_shown_in_detail(world, monkeypatch):
    def broken(*args):
        raise OSError(28, "No space left", "/secret/path")

    monkeypatch.setattr("core.import_service.copy_local_tree", broken)
    with TestClient(world.app) as client:
        body = finish(client, client.post("/api/imports", json=local()))
    assert body["status"] == "failed" and "secret" not in body["error"]
    assert world.leftovers() == []


def test_one_at_a_time_and_an_id_is_taken_while_it_is_imported(world, monkeypatch):
    from core import import_service

    running, most, release = [], [], threading.Event()
    original = import_service.copy_local_tree

    def slow(*args):
        running.append(1)
        most.append(len(running))
        assert release.wait(10)
        running.pop()
        return original(*args)

    monkeypatch.setattr(import_service, "copy_local_tree", slow)
    with TestClient(world.app) as client:
        first = client.post("/api/imports", json=local("a"))
        second = client.post("/api/imports", json=local("b"))
        assert client.post("/api/imports", json=local("a")).status_code == 409
        assert client.post("/api/imports", json=local("b")).status_code == 409
        release.set()
        assert [finish(client, r)["status"] for r in (first, second)] == ["done", "done"]
    assert most == [1, 1]


@pytest.mark.parametrize(("body", "status"), [
    ([], 422), ({}, 422), ({"project_id": "shop"}, 422),
    (local("Shop"), 422), (local("../x"), 422), (local(".x"), 422), (local("-x"), 422), (local("x\n"), 422),
    (local("logs"), 422), (local("a" * 51), 422), (local(7), 422),
    (local(path="../projects"), 422), (local(path="/etc"), 422), (local(path="missing"), 422), (local(path=None), 422),
    ({**local(), "extra": 1}, 422),
    ({"project_id": "shop", "source": {"type": "zip", "path": "x"}}, 422),
    ({"project_id": "shop", "source": {"type": "local", "path": "demo", "url": "x"}}, 422),
    (github(url="http://github.com/o/r"), 422), (github(ref="../x"), 422), (github(ref=1), 422),
    (local("there"), 409), (local("known"), 409),
])
def test_refused_requests_write_nothing(world, body, status):
    (world.projects_dir / "there").mkdir(parents=True)
    with TestClient(world.app) as client:
        world.runtime.run_on_loop(world.projects.create_from_migration("known", settings={}, tasks=[]))
        before = sorted(world.projects_dir.rglob("*"))
        response = client.post("/api/imports", json=body)
        assert response.status_code == status and isinstance(response.json()["detail"], str)
        assert sorted(world.projects_dir.rglob("*")) == before
    assert world.imports._imports == {}


def test_without_an_import_root(world, monkeypatch):
    with TestClient(world.app) as client:
        for value in ("", str(world.root / "missing")):
            monkeypatch.setenv("IMPORT_ROOT", value)
            assert client.get("/api/imports/local-dirs").json() == {"enabled": False, "dirs": []}
            assert client.post("/api/imports", json=local()).status_code == 409


def test_unknown_imports_and_bad_json(world):
    with TestClient(world.app) as client:
        for import_id in ("nope", "7e0a5a0e-0000-4000-8000-000000000000"):
            assert client.get(f"/api/imports/{import_id}").status_code == 404
        assert client.post("/api/imports", content=b"{").status_code == 422


def test_file_mode_has_no_imports(tmp_path):
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        assert client.get("/api/imports/local-dirs").json() == {"enabled": False, "dirs": []}
        assert client.post("/api/imports", json=local()).status_code == 409


def test_a_restart_ends_the_import_and_removes_only_its_folder(world):
    import asyncio

    row = record("copying", project_id="shop")
    asyncio.run(world.imports.create(row))
    (world.projects_dir / f".import-{row.id}" / "source").mkdir(parents=True)
    (world.projects_dir / ".import-mine").mkdir()
    with TestClient(world.app) as client:
        body = client.get(f"/api/imports/{row.id}").json()
        assert body["status"] == "failed" and "重新啟動" in body["error"]
        assert world.leftovers() == [".import-mine"]
        assert finish(client, client.post("/api/imports", json=local()))["status"] == "done"
