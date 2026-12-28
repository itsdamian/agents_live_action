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
import logging
import threading
import time
import uuid
from collections.abc import Iterator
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
MAX_EXEC_TIMEOUT_S = 1200
MAX_OUTPUT_BYTES = 1024 * 1024         # per command (plan E7)
HEAD_BYTES = 64 * 1024                 # kept from the start of the output
MIN_OUTPUT_BYTES = 1024
logger = logging.getLogger(__name__)

MAX_OWNER_CHARS = 300
TTL_GRACE_S = 3                        # slot is freed this long after the container's own ttl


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


class Busy(SandboxError):
    status = 503


class OutputBuffer:
    """Keeps the head and the tail of a command's output, never more than `limit` bytes
    (plus a one-line marker), however much the command prints."""

    def __init__(self, limit: int) -> None:
        self.limit = max(MIN_OUTPUT_BYTES, min(limit, MAX_OUTPUT_BYTES))
        self.head_size = min(HEAD_BYTES, self.limit // 2)
        self.tail_size = self.limit - self.head_size
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.head_size - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > self.tail_size:
                del self.tail[: len(self.tail) - self.tail_size]

    @property
    def truncated(self) -> bool:
        return self.total > self.limit

    def text(self) -> str:
        dec = lambda b: bytes(b).decode("utf-8", errors="replace")  # noqa: E731
        if not self.truncated:
            return dec(self.head + self.tail)
        dropped = self.total - self.limit
        return dec(self.head) + f"\n…[truncated {dropped} bytes]…\n" + dec(self.tail)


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
    def __init__(self, client: Any, allowlist: list[str], runtime: str | None = None,
                 max_workspaces: int = 3, queue_timeout_s: float = 900) -> None:
        self.client = client
        self.allowlist = list(allowlist)
        self.runtime = runtime or None
        self.queue_timeout_s = queue_timeout_s
        self._lock = threading.Lock()
        # Concurrency limit: a slot is taken when a workspace is created and given back on
        # delete, on a timed-out kill, or (as a safety net) shortly after its ttl.
        self._slots = threading.BoundedSemaphore(max(1, max_workspaces))
        self._held: dict[str, threading.Timer] = {}
        self._owners: dict[str, str] = {}  # owner -> its latest workspace
        self._asking: dict[str, object] = {}  # owner -> its latest ``create`` still under way

    def release(self, ws_id: str) -> None:
        """Give a workspace's slot back. Idempotent."""
        with self._lock:
            timer = self._held.pop(ws_id, None)
            for owner in [o for o, held in self._owners.items() if held == ws_id]:
                del self._owners[owner]
        if timer is not None:
            timer.cancel()
            self._slots.release()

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
    def create(self, image: str, env: Any, ttl_s: Any, files_tar: bytes, owner: Any = None) -> str:
        """Start a workspace. ``owner`` names whoever needs one workspace at a time: what it still has
        is removed first (its backend was killed and started again), so it can not block its own place."""

        import docker
        import docker.errors as de

        if not isinstance(image, str) or image not in self.allowlist:
            raise ImageNotAllowed(f"image not in allowlist: {image!r}")
        env = validate_env(env)
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or not (MIN_TTL_S <= ttl_s <= MAX_TTL_S):
            raise BadRequest(f"ttl_s must be an integer in [{MIN_TTL_S}, {MAX_TTL_S}]")
        if owner is not None and not (isinstance(owner, str) and 0 < len(owner) <= MAX_OWNER_CHARS):
            raise BadRequest(f"owner must be a string of 1 to {MAX_OWNER_CHARS} characters")
        archive = repack_tar(files_tar)
        if owner is None:
            return self._create(image, env, ttl_s, archive)
        # An earlier ``create`` of this owner may still wait for a place or an image, with nobody left
        # to use what it makes: the latest one wins, the others give up.
        mine = object()
        with self._lock:
            left_behind = self._owners.get(owner)
            self._asking[owner] = mine
        try:
            if left_behind is not None:
                try:
                    self.delete(left_behind)
                except Exception:  # noqa: BLE001 - its place is free either way, and its TTL ends it
                    logger.warning("Could not remove left-behind workspace %s", left_behind, exc_info=True)
            return self._create(image, env, ttl_s, archive, owner, mine)
        finally:
            with self._lock:
                if self._asking.get(owner) is mine:
                    del self._asking[owner]

    def _create(self, image: str, env: dict[str, str], ttl_s: int, archive: bytes,
                owner: str | None = None, mine: object | None = None) -> str:
        if not self._slots.acquire(timeout=self.queue_timeout_s):
            raise Busy("too many running workspaces; timed out waiting for a free slot")
        ok = False
        try:
            if owner is not None and self._asking.get(owner) is not mine:
                raise Busy("replaced by a newer request of the same owner")
            ws_id = self._create_locked_slot(image, env, ttl_s, archive)
            ok = True
        finally:
            if not ok:
                self._slots.release()
        if owner is not None:
            with self._lock:
                replaced = self._asking.get(owner) is not mine
                if not replaced and ws_id in self._held:
                    self._owners[owner] = ws_id
            if replaced:
                self.delete(ws_id)
                raise Busy("replaced by a newer request of the same owner")
        return ws_id

    def _create_locked_slot(self, image: str, env: dict[str, str], ttl_s: int, archive: bytes) -> str:
        import docker
        import docker.errors as de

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
            tmpfs={"/tmp": "size=256m,exec"},  # exec: go test / Maven run binaries from /tmp (plan E7)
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
        timer = threading.Timer(ttl_s + TTL_GRACE_S, self.release, [ws_id])
        timer.daemon = True
        with self._lock:
            self._held[ws_id] = timer
        timer.start()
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
            try:
                container = self.get(ws_id)
            except WorkspaceNotFound:
                return
            self._force_remove(container)
        finally:
            self.release(ws_id)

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

    def prepare_exec(self, ws_id: str, argv: list[str], timeout_s: int,
                     max_output_bytes: int = MAX_OUTPUT_BYTES) -> Iterator[dict[str, Any]]:
        """Validate and look the workspace up now (so the API can answer 404 before it
        starts streaming), then return the event stream for the command."""
        container = self.get(ws_id)
        container.reload()
        if container.status != "running":
            raise WorkspaceNotFound(f"workspace is not running: {ws_id}")
        return self._exec_events(container, ws_id, argv, timeout_s, max_output_bytes)

    def _exec_events(self, container: Any, ws_id: str, argv: list[str], timeout_s: int,
                     max_output_bytes: int) -> Iterator[dict[str, Any]]:
        import docker.errors as de

        yield {"type": "started"}
        api = self.client.api
        buf = OutputBuffer(max_output_bytes)
        timed_out = threading.Event()

        def on_timeout() -> None:
            # Kill the whole container (also stops fork bombs); auto_remove cleans it up.
            timed_out.set()
            try:
                container.kill()
            except Exception:  # noqa: BLE001 - already gone is fine
                pass
            self.release(ws_id)

        timer = threading.Timer(timeout_s, on_timeout)
        timer.daemon = True
        timer.start()
        t0 = time.perf_counter()
        exit_code: int | None = None
        try:
            try:
                eid = api.exec_create(container.id, argv, user=f"{SANDBOX_UID}:{SANDBOX_UID}",
                                      workdir=WORKDIR, stdout=True, stderr=True)["Id"]
                for chunk in api.exec_start(eid, stream=True):
                    buf.add(chunk)
                exit_code = api.exec_inspect(eid).get("ExitCode")
            except de.DockerException as e:
                if timed_out.is_set():
                    pass  # the container was killed under the command; expected
                elif "executable file not found" in str(e) or "no such file or directory" in str(e):
                    exit_code = 127
                    buf.add(f"{argv[0]}: executable file not found\n".encode())
                else:
                    yield {"type": "error", "message": f"docker error: {e}"}
                    return
        finally:
            timer.cancel()
        yield {
            "type": "exited",
            "exit_code": -1 if timed_out.is_set() or exit_code is None else exit_code,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "timed_out": timed_out.is_set(),
            "truncated": buf.truncated,
            "output": buf.text(),
        }

    def cleanup_stale(self) -> int:
        """Remove every container this runner ever labelled (called on start-up)."""
        n = 0
        for c in self.client.containers.list(all=True, filters={"label": f"{LABEL}=1"}):
            self._force_remove(c)
            n += 1
        return n
