"""Sandbox workspaces (plan E7): one throw-away container per workspace.

Every container parameter is hard-coded here; callers can only choose an image from
the runner's allowlist, environment variables and a TTL. The upload tar is re-packed
(owner 65534, safe paths only) and placed under /workspace/src — the anonymous volume's
root is owned by root and cannot be changed, so the writable tree is the `src/`
subdirectory (Task 1 spike).
"""
from __future__ import annotations

import io
import posixpath
import re
import tarfile
import threading
import uuid
from typing import Any

SANDBOX_UID = 65534
WORKSPACE_ROOT = "/workspace"
WORKDIR = "/workspace/src"
LABEL = "ala.runner"
LABEL_ID = "ala.workspace"
ID_RE = re.compile(r"^[0-9a-f]{32}$")
SECRET_KEY_RE = re.compile(r"(_KEY|_TOKEN|_SECRET)$", re.IGNORECASE)

MAX_TAR_BYTES = 32 * 1024 * 1024       # uncompressed payload (project copy ≤ 20 MB + SWE files ≤ 5 MB)
MAX_TAR_FILES = 20000
MIN_TTL_S, MAX_TTL_S = 5, 3600


class SandboxError(Exception):
    """Base class; `status` is the HTTP status the API maps it to."""
    status = 500


class ImageNotAllowed(SandboxError):
    status = 403


class ImageNotFound(SandboxError):
    status = 404


class BadRequest(SandboxError):
    status = 422


class DockerUnavailable(SandboxError):
    status = 503


class WorkspaceNotFound(SandboxError):
    status = 404


def repack_tar(data: bytes, max_bytes: int = MAX_TAR_BYTES, max_files: int = MAX_TAR_FILES) -> bytes:
    """Re-pack an upload so it can only ever land inside /workspace/src, owned by 65534."""
    out = io.BytesIO()
    total = 0
    count = 0
    seen: set[str] = set()

    def add_dir(path: str, mtime: int = 0) -> None:
        d = tarfile.TarInfo(f"src/{path}")
        d.type, d.mode, d.uid, d.gid, d.mtime = tarfile.DIRTYPE, 0o755, SANDBOX_UID, SANDBOX_UID, mtime
        dst.addfile(d)
        seen.add(path)

    def ensure_parents(path: str) -> None:
        # Docker creates missing parents as root; make every parent an explicit 65534-owned dir.
        parent = posixpath.dirname(path)
        if parent and parent not in seen:
            ensure_parents(parent)
            add_dir(parent)

    try:
        src = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    except tarfile.TarError as e:
        raise BadRequest(f"files is not a valid tar: {e}") from e
    with src, tarfile.open(fileobj=out, mode="w") as dst:
        root = tarfile.TarInfo("src")
        root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o755, SANDBOX_UID, SANDBOX_UID
        dst.addfile(root)
        try:
            members = src.getmembers()
        except tarfile.TarError as e:
            raise BadRequest(f"files is not a valid tar: {e}") from e
        for m in members:
            name = m.name
            if "\x00" in name or "\\" in name:
                raise BadRequest(f"unsafe path in tar: {name!r}")
            norm = posixpath.normpath(name)
            if norm == ".":
                continue
            if norm.startswith("/") or norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
                raise BadRequest(f"unsafe path in tar: {name!r}")
            if not (m.isreg() or m.isdir()):
                raise BadRequest(f"unsupported entry type in tar: {name!r}")
            count += 1
            if count > max_files:
                raise BadRequest(f"too many files in tar (> {max_files})")
            if norm in seen:
                continue  # later duplicates of the same path are ignored
            ensure_parents(norm)
            if m.isdir():
                add_dir(norm, int(m.mtime))
                continue
            seen.add(norm)
            ti = tarfile.TarInfo(f"src/{norm}")
            ti.uid = ti.gid = SANDBOX_UID
            ti.uname = ti.gname = ""
            ti.mtime = int(m.mtime)
            total += m.size
            if total > max_bytes:
                raise BadRequest(f"tar payload too large (> {max_bytes} bytes)")
            ti.size = m.size
            ti.mode = 0o755 if m.mode & 0o111 else 0o644
            f = src.extractfile(m)
            dst.addfile(ti, f)
    return out.getvalue()


def validate_env(env: Any) -> dict[str, str]:
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise BadRequest("env must be an object")
    clean: dict[str, str] = {}
    for k, v in env.items():
        if not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            raise BadRequest(f"invalid env name: {k!r}")
        if SECRET_KEY_RE.search(k):
            raise BadRequest(f"env name looks like a secret: {k}")
        if not isinstance(v, str):
            raise BadRequest(f"env value must be a string: {k}")
        clean[k] = v
    return clean


class SandboxManager:
    def __init__(self, client: Any, allowlist: list[str], runtime: str | None = None) -> None:
        self.client = client
        self.allowlist = list(allowlist)
        self.runtime = runtime or None
        self._lock = threading.Lock()

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _name(ws_id: str) -> str:
        return f"ala-ws-{ws_id}"

    def _ensure_image(self, image: str) -> None:
        import docker.errors as de

        try:
            self.client.images.get(image)
            return
        except de.ImageNotFound:
            pass
        except de.DockerException as e:
            raise DockerUnavailable(str(e)) from e
        try:
            self.client.images.pull(image)
        except (de.ImageNotFound, de.NotFound) as e:
            raise ImageNotFound(f"image not found: {image}") from e
        except de.APIError as e:
            # Registry says no (typo, no such tag, no access, offline)
            raise ImageNotFound(f"cannot pull image {image}: {getattr(e, 'explanation', None) or e}") from e
        except de.DockerException as e:
            raise DockerUnavailable(str(e)) from e

    # -- API ---------------------------------------------------------------
    def create(self, image: str, env: Any, ttl_s: Any, files_tar: bytes) -> str:
        import docker
        import docker.errors as de

        if not isinstance(image, str) or image not in self.allowlist:
            raise ImageNotAllowed(f"image not in allowlist: {image!r}")
        env = validate_env(env)
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or not (MIN_TTL_S <= ttl_s <= MAX_TTL_S):
            raise BadRequest(f"ttl_s must be an integer in [{MIN_TTL_S}, {MAX_TTL_S}]")
        archive = repack_tar(files_tar)
        self._ensure_image(image)

        ws_id = uuid.uuid4().hex
        kwargs: dict[str, Any] = dict(
            image=image,
            entrypoint=["sleep"],
            command=[str(ttl_s)],
            name=self._name(ws_id),
            network_mode="none",
            user=f"{SANDBOX_UID}:{SANDBOX_UID}",
            read_only=True,
            tmpfs={"/tmp": "size=256m"},
            mounts=[docker.types.Mount(target=WORKSPACE_ROOT, source=None, type="volume")],
            working_dir=WORKDIR,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            mem_limit="1g",
            memswap_limit="1g",
            nano_cpus=int(1e9),
            pids_limit=256,
            environment=env,
            labels={LABEL: "1", LABEL_ID: ws_id},
            auto_remove=True,
        )
        if self.runtime:
            kwargs["runtime"] = self.runtime
        container = None
        try:
            container = self.client.containers.create(**kwargs)
            container.put_archive(WORKSPACE_ROOT, archive)
            container.start()
        except de.DockerException as e:
            if container is not None:
                self._force_remove(container)
            raise DockerUnavailable(f"cannot start sandbox: {e}") from e
        return ws_id

    def get(self, ws_id: str) -> Any:
        import docker.errors as de

        if not ID_RE.match(ws_id or ""):
            raise WorkspaceNotFound(ws_id)
        try:
            return self.client.containers.get(self._name(ws_id))
        except de.NotFound as e:
            raise WorkspaceNotFound(ws_id) from e
        except de.DockerException as e:
            raise DockerUnavailable(str(e)) from e

    def delete(self, ws_id: str) -> None:
        """Idempotent: a workspace that is already gone is fine."""
        try:
            container = self.get(ws_id)
        except WorkspaceNotFound:
            return
        self._force_remove(container)

    @staticmethod
    def _force_remove(container: Any) -> None:
        import docker.errors as de

        try:
            container.remove(force=True, v=True)
        except de.NotFound:
            pass
        except de.APIError as e:
            # `auto_remove` may already be removing it; that is the outcome we want.
            if "removal of container" in str(e) and "already in progress" in str(e):
                return
            if getattr(e, "status_code", None) == 409:
                return
            raise

    def cleanup_stale(self) -> int:
        """Remove every container this runner ever labelled (called on start-up)."""
        n = 0
        for c in self.client.containers.list(all=True, filters={"label": f"{LABEL}=1"}):
            self._force_remove(c)
            n += 1
        return n
