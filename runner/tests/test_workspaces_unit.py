"""No Docker needed: tar re-packing, env validation, auth and request validation."""
import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

from app import create_app
from conftest import make_tar
from sandbox import BadRequest, repack_tar, validate_env


def names(data):
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        return {m.name: m for m in tf.getmembers()}


def test_repack_puts_everything_under_src_owned_by_65534():
    out = names(repack_tar(make_tar({"a.txt": "1", "d/b.txt": "2"})))
    assert set(out) == {"src", "src/a.txt", "src/d", "src/d/b.txt"}
    assert all(m.uid == 65534 and m.gid == 65534 for m in out.values())
    assert out["src"].isdir() and out["src/a.txt"].mode == 0o644


def test_repack_adds_explicit_owned_parent_dirs():
    # Docker would create implicit parents as root, which the sandbox user cannot write to.
    out = names(repack_tar(make_tar({"a/b/c.txt": "1", "a/x.txt": "2"})))
    assert {"src/a", "src/a/b"} <= set(out)
    assert out["src/a"].isdir() and out["src/a/b"].isdir()
    assert out["src/a"].uid == out["src/a/b"].uid == 65534
    assert list(out).count("src/a") == 1


def test_repack_keeps_executable_bit_only():
    ti = tarfile.TarInfo("run.sh")
    ti.size = 1
    ti.mode = 0o4777  # setuid must not survive
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        tf.addfile(ti, io.BytesIO(b"x"))
    assert names(repack_tar(buf.getvalue()))["src/run.sh"].mode == 0o755


def test_repack_strips_dot_prefix_and_dedupes():
    out = names(repack_tar(make_tar({"./a.txt": "1"})))
    assert "src/a.txt" in out


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x", "a/../../x", "..", "a\\b"])
def test_repack_rejects_unsafe_paths(bad):
    with pytest.raises(BadRequest):
        repack_tar(make_tar({bad: "x"}))


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE])
def test_repack_rejects_links_and_devices(kind):
    ti = tarfile.TarInfo("evil")
    ti.type, ti.linkname = kind, "/etc/passwd"
    with pytest.raises(BadRequest):
        repack_tar(make_tar(extra=[ti]))


def test_repack_rejects_garbage_and_limits():
    with pytest.raises(BadRequest):
        repack_tar(b"not a tar")
    with pytest.raises(BadRequest):
        repack_tar(make_tar({"big": "x" * 100}), max_bytes=10)
    with pytest.raises(BadRequest):
        repack_tar(make_tar({"a": "1", "b": "2"}), max_files=1)


def test_validate_env():
    assert validate_env(None) == {}
    assert validate_env({"GOPROXY": "off"}) == {"GOPROXY": "off"}
    for bad in ({"API_KEY": "x"}, {"MY_TOKEN": "x"}, {"X_SECRET": "x"}, {"a-b": "x"}, {"A": 1}, ["A"]):
        with pytest.raises(BadRequest):
            validate_env(bad)


class FakeDocker:
    """Would blow up if any test reached Docker."""
    def __getattr__(self, name):
        raise AssertionError(f"unexpected Docker call: {name}")


@pytest.fixture
def client(tmp_path):
    app = create_app(token_path=str(tmp_path / "t"), docker_client_factory=FakeDocker,
                     image_allowlist=["ok:1"])
    c = TestClient(app)
    return app, c


def spec(**kw):
    return {"spec": json.dumps({"image": "ok:1", "ttl_s": 60, **kw})}


def test_v1_routes_require_token(client):
    app, c = client
    files = {"files": ("w.tar", make_tar({"a": "1"}))}
    assert c.post("/v1/workspaces", data=spec(), files=files).status_code == 401
    assert c.delete("/v1/workspaces/" + "a" * 32).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert c.post("/v1/workspaces", data=spec(), files=files, headers=bad).status_code == 401
    assert c.delete("/v1/workspaces/" + "a" * 32, headers=bad).status_code == 401


def test_create_rejects_image_outside_allowlist(client):
    app, c = client
    h = {"Authorization": f"Bearer {app.state.token}"}
    r = c.post("/v1/workspaces", data=spec(image="evil:latest"), headers=h,
               files={"files": ("w.tar", make_tar({"a": "1"}))})
    assert r.status_code == 403


@pytest.mark.parametrize("data,status", [
    ({"spec": "not json"}, 422),
    ({"spec": "[]"}, 422),
    (spec(ttl_s=1), 422),
    (spec(ttl_s=99999), 422),
    (spec(ttl_s="60"), 422),
    (spec(env={"API_KEY": "x"}), 422),
])
def test_create_validates_spec(client, data, status):
    app, c = client
    h = {"Authorization": f"Bearer {app.state.token}"}
    r = c.post("/v1/workspaces", data=data, headers=h, files={"files": ("w.tar", make_tar({"a": "1"}))})
    assert r.status_code == status


def test_create_rejects_bad_tar_before_touching_docker(client):
    app, c = client
    h = {"Authorization": f"Bearer {app.state.token}"}
    r = c.post("/v1/workspaces", data=spec(), headers=h, files={"files": ("w.tar", b"garbage")})
    assert r.status_code == 422


def test_delete_with_malformed_id_is_a_noop(client):
    app, c = client
    h = {"Authorization": f"Bearer {app.state.token}"}
    assert c.delete("/v1/workspaces/..%2Fetc", headers=h).status_code in (204, 404)
    assert c.delete("/v1/workspaces/not-hex", headers=h).status_code == 204


# ---- exec: output buffer and request validation (no Docker) ----
from sandbox import HEAD_BYTES, OutputBuffer  # noqa: E402


def test_output_buffer_keeps_everything_under_the_limit():
    b = OutputBuffer(10_000)
    for part in (b"hello ", b"world"):
        b.add(part)
    assert b.text() == "hello world" and not b.truncated


def test_output_buffer_keeps_head_and_tail_and_bounds_memory():
    b = OutputBuffer(100_000)
    b.add(b"HEAD" + b"x" * 500_000)
    b.add(b"y" * 500_000 + b"TAIL")
    assert b.truncated and b.total == 1_000_008
    assert len(b.head) == 50_000 and len(b.tail) == 50_000  # head = limit // 2 for small limits
    text = b.text()
    assert text.startswith("HEAD") and text.endswith("TAIL")
    assert "[truncated 900008 bytes]" in text
    assert len(text) < 100_000 + 100


def test_output_buffer_default_limit_keeps_a_64k_head():
    b = OutputBuffer(1024 * 1024)
    b.add(b"x" * 3_000_000)
    assert len(b.head) == HEAD_BYTES and len(b.head) + len(b.tail) == 1024 * 1024


def test_output_buffer_small_limit_and_bad_utf8():
    b = OutputBuffer(1)  # clamped to the minimum
    assert b.limit == 1024
    b.add("é".encode()[:1] + b"ok")  # a cut multi-byte char must not raise
    assert "ok" in b.text()


def test_exec_requires_token_and_validates_body(client):
    app, c = client
    url = "/v1/workspaces/" + "a" * 32 + "/exec"
    assert c.post(url, json={"argv": ["ls"]}).status_code == 401
    h = {"Authorization": f"Bearer {app.state.token}"}
    for bad in ({}, {"argv": []}, {"argv": [""]}, {"argv": ["ls"], "timeout_s": 0},
                {"argv": ["ls"], "timeout_s": 99999}, {"argv": ["ls"], "max_output_bytes": 5},
                {"argv": ["ls"] * 33}, {"argv": [1]}):
        assert c.post(url, json=bad, headers=h).status_code == 422, bad


def test_exec_unknown_or_malformed_workspace_is_404(client):
    app, c = client
    h = {"Authorization": f"Bearer {app.state.token}"}
    # malformed id is rejected before Docker is touched (FakeDocker would raise)
    assert c.post("/v1/workspaces/not-hex/exec", json={"argv": ["ls"]}, headers=h).status_code == 404
