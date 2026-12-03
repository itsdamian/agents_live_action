import stat

import pytest
from fastapi.testclient import TestClient

from app import create_app
from auth import load_or_create_token


class FakeImages:
    def __init__(self, have): self.have = have
    def get(self, ref):
        if ref not in self.have:
            raise LookupError(ref)


class FakeDocker:
    def __init__(self, have=()): self.images = FakeImages(have)
    def ping(self): return True


def make(tmp_path, docker=None, allow=()):
    app = create_app(token_path=str(tmp_path / "token"),
                     docker_client_factory=lambda: docker or FakeDocker(),
                     image_allowlist=list(allow))
    return app, TestClient(app)


def bearer(app, token=None):
    return {"Authorization": f"Bearer {token or app.state.token}"}


def test_health_requires_token(tmp_path):
    app, c = make(tmp_path)
    assert c.get("/health").status_code == 401
    assert c.get("/health").headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Bearer wrong", "wrong", "Basic abc", "Bearer ", "Bearer"])
def test_health_rejects_bad_token(tmp_path, header):
    app, c = make(tmp_path)
    assert c.get("/health", headers={"Authorization": header}).status_code == 401


def test_health_ok_with_token(tmp_path):
    app, c = make(tmp_path, FakeDocker(have=["a:1"]), allow=["a:1", "b:2"])
    r = c.get("/health", headers=bearer(app))
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "docker": True, "images": ["a:1"]}


def test_health_degraded_when_docker_down(tmp_path):
    def boom(): raise RuntimeError("no daemon")
    app = create_app(token_path=str(tmp_path / "t"), docker_client_factory=boom)
    r = TestClient(app).get("/health", headers=bearer(app))
    assert r.status_code == 200
    assert r.json() == {"status": "degraded", "docker": False, "images": []}


def test_docs_not_exposed(tmp_path):
    # /v1/* 401 tests arrive with the routes in Task 3 (the /v1 router is empty for now).
    app, c = make(tmp_path)
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404


def test_token_created_0600_and_reused(tmp_path):
    p = tmp_path / "sub" / "token"
    t1 = load_or_create_token(p)
    assert len(t1) >= 32
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert load_or_create_token(p) == t1
    # a second app start keeps the same token
    a1 = create_app(token_path=str(p), docker_client_factory=FakeDocker)
    a2 = create_app(token_path=str(p), docker_client_factory=FakeDocker)
    assert a1.state.token == a2.state.token == t1


def test_empty_token_file_is_replaced(tmp_path):
    p = tmp_path / "token"
    p.write_text("")
    assert len(load_or_create_token(p)) >= 32
