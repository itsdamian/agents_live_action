import io
import json
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from app import create_app

IMAGE = "alpine:3.20"


def make_tar(files: dict[str, str | bytes] | None = None, extra=()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path, content in (files or {}).items():
            data = content.encode() if isinstance(content, str) else content
            ti = tarfile.TarInfo(path)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
        for ti in extra:
            tf.addfile(ti)
    return buf.getvalue()


def _docker_unavailable_reason():
    try:
        import docker

        docker.from_env().ping()
    except Exception as e:  # noqa: BLE001
        return f"Docker is unavailable: {e}"
    return None


def require_docker() -> None:
    """Skip locally without Docker, but fail in CI so integration tests never silently vanish."""
    reason = _docker_unavailable_reason()
    if reason is None:
        return
    if os.environ.get("CI", "").lower() == "true":
        pytest.fail(f"{reason} (CI=true: integration tests must run)", pytrace=False)
    pytest.skip(reason)


@pytest.fixture(scope="session")
def docker_client():
    require_docker()
    import docker

    c = docker.from_env()
    try:
        c.images.get(IMAGE)
    except docker.errors.ImageNotFound:
        c.images.pull(IMAGE)
    return c


def remove_sandboxes(client) -> None:
    """Remove every sandbox. They remove themselves too (auto_remove), so one may vanish between the
    listing and the removal: that is fine, anything else Docker says is not."""
    import docker

    for c in client.containers.list(all=True, filters={"label": "ala.runner=1"}):
        try:
            c.remove(force=True, v=True)
        except docker.errors.NotFound:
            pass
        except docker.errors.APIError as exc:
            if "already in progress" not in str(exc):
                raise


@pytest.fixture
def real_app(tmp_path, docker_client):
    app = create_app(token_path=str(tmp_path / "token"), image_allowlist=[IMAGE])
    with TestClient(app) as client:  # runs the lifespan (start-up cleanup)
        client.headers["Authorization"] = f"Bearer {app.state.token}"
        yield app, client
    # safety net: never leave sandboxes behind
    remove_sandboxes(docker_client)


def create_ws(client, tar=None, image=IMAGE, env=None, ttl_s=60):
    return client.post(
        "/v1/workspaces",
        data={"spec": json.dumps({"image": image, "env": env or {}, "ttl_s": ttl_s})},
        files={"files": ("w.tar", tar if tar is not None else make_tar({"hello.txt": "hi\n"}))},
    )


def run(client, ws_id, argv, timeout_s=30, **kw):
    """POST exec and return the list of NDJSON events."""
    with client.stream("POST", f"/v1/workspaces/{ws_id}/exec",
                       json={"argv": argv, "timeout_s": timeout_s, **kw}) as r:
        assert r.status_code == 200, r.read()
        assert r.headers["content-type"].startswith("application/x-ndjson")
        return [json.loads(line) for line in r.iter_lines() if line]
