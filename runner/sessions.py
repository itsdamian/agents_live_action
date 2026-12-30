"""Claude Code sessions (specs/claude-session-lines, plan S5-S7): /v1/sessions.

A session is two volumes, the project copy and Claude's own files; each turn is one container on them, in a
network of its own where only the gateway is. The output is the container's log and the result its exit code,
so nobody has to stay connected and nothing is lost when the backend or this service restarts: Docker holds
all state, this module none. As in ``sandbox.py`` every container parameter is set here.

What a session leaves behind is hostile. Its files are never fetched through its own container (Docker keeps
that locked while it reads, a sparse file of terabytes for hours) but by a helper of ours that sees them
read-only, and one session's trouble must not keep another one waiting.
"""
from __future__ import annotations

import io
import json
import logging
import re
import tarfile
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from auth import require_token
from sandbox import (SANDBOX_UID, BadRequest, Busy, DockerUnavailable, ImageNotAllowed, ImageNotFound,
                     SandboxError, repack_tar, validate_env)

log = logging.getLogger("runner.sessions")

CLAUDE_IMAGE = "ala-claude-cli:2.1.358-1"  # built by compose.runner.yml (runner/images/claude-cli)
LABEL = "ala.session"                      # the session's id
LABEL_SPACE = "ala.session.space"          # which installation it belongs to
LABEL_TURN = "ala.session.turn"
LABEL_DEADLINE = "ala.session.deadline"
LABEL_READER = "ala.session.reader"
LABEL_GATEWAY = "ala.gateway"              # on the gateway container: its installation
WORKDIR, HOME = "/work/src", "/state/home"
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
MAX_UPLOAD = 40 * 1024 * 1024
MAX_EXPORT = 1024 * 1024 * 1024
MAX_NOTES = 64 * 1024
MAX_FILE = 1024 * 1024 * 1024          # one file a session may write
READ_TIMEOUT_S = 180
# The only tools of the CLI a session has. Not among them: the web, and whatever starts agents past the
# limit (Workflow) or work that outlives the turn (Cron...).
TOOLS = ("Agent", "Bash", "Read", "Edit", "Write", "NotebookEdit", "Monitor", "SendMessage", "TaskStop")
STOP_GRACE_S = 10
SWEEP_S = 10


class SessionNotFound(SandboxError):
    status = 404


class Conflict(SandboxError):
    status = 409


class Role(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=300)
    prompt: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, pattern=r"^claude-[a-z0-9-]{1,60}$")


class Turn(BaseModel):
    """What the backend may choose; everything else about a turn is fixed in :func:`_argv` and ``start``."""

    image: str
    prompt: str = Field(min_length=1, max_length=400_000)
    system: str = Field(default="", max_length=400_000)
    token: str = Field(min_length=1, max_length=200)
    model: str = Field(pattern=r"^claude-[a-z0-9-]{1,60}$")
    claude_session: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    resume: bool = False
    budget_usd: float = Field(gt=0, le=1000)
    max_concurrent: int = Field(ge=1, le=16)
    max_total: int = Field(ge=0, le=100)
    timeout_s: int = Field(ge=1, le=4 * 3600)
    agents: dict[str, Role] = Field(default_factory=dict, max_length=16)
    env: dict[str, str] = Field(default_factory=dict)


def _argv(turn: Turn, n: int) -> list[str]:
    argv = [
        "/opt/claude/claude", "-p", "--model", turn.model, "--output-format", "stream-json", "--verbose",
        "--forward-subagent-text", "--permission-mode", "bypassPermissions",
        # No settings but ours: neither the project's (hooks, MCP servers) nor what an earlier turn of this
        # session may have written into its home.
        "--setting-sources", "", "--strict-mcp-config", "--settings", "/opt/claude/settings.json",
        "--tools", ",".join(TOOLS), "--max-budget-usd", f"{turn.budget_usd:.6f}",
        "--append-system-prompt-file", f"{HOME}/turn-{n}.system",
        "--resume" if turn.resume else "--session-id", turn.claude_session,
    ]
    if turn.agents:
        argv += ["--agents", json.dumps({k: v.model_dump(exclude_none=True) for k, v in turn.agents.items()}, ensure_ascii=False)]
    # The prompt comes from a file: it may be longer than a command line. Our init passes signals on.
    return ["sh", "-c", 'exec "$0" "$@" < "$ALA_PROMPT"', *argv]


def _tar(files: dict[str, str]) -> bytes:
    """``home/`` and files in it, owned by the sandbox user (the root of a volume belongs to root)."""

    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        folder = tarfile.TarInfo("home")
        folder.type, folder.mode, folder.uid, folder.gid = tarfile.DIRTYPE, 0o700, SANDBOX_UID, SANDBOX_UID
        tar.addfile(folder)
        for name, text in files.items():
            data = text.encode("utf-8", "replace")
            info = tarfile.TarInfo(f"home/{name}")
            info.size, info.mode, info.uid, info.gid = len(data), 0o600, SANDBOX_UID, SANDBOX_UID
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _when(stamp: str) -> float:
    """Docker's time (nanoseconds, UTC) as a Unix time."""

    return datetime.fromisoformat(stamp[:19]).replace(tzinfo=timezone.utc).timestamp()


class SessionManager:
    def __init__(self, client: Any, allowlist: list[str], space: str, max_running: int = 3,
                 claude_image: str = CLAUDE_IMAGE, runtime: str | None = None) -> None:
        self.client, self.allowlist, self.space = client, list(allowlist), space
        self.max_running, self.claude_image, self.runtime = max_running, claude_image, runtime
        # One operation at a time on a session (sessions share a few locks); ``_starting`` guards the count
        # of the running ones and the volume with the CLI. Always taken in this order.
        self._locks = [threading.Lock() for _ in range(64)]
        self._starting = threading.Lock()

    def _lock(self, id: str) -> threading.Lock:
        return self._locks[hash(id) % len(self._locks)]

    # -- what Docker holds --------------------------------------------------
    def _labels(self, id: str, **more: str) -> dict[str, str]:
        return {LABEL: id, LABEL_SPACE: self.space, **more}

    def _filter(self, id: str | None = None) -> dict[str, list[str]]:
        return {"label": [f"{LABEL_SPACE}={self.space}"] + ([f"{LABEL}={id}"] if id else [])}

    def _containers(self, id: str | None = None, running: bool = False) -> list[Any]:
        # ``sparse``: without it Docker is asked about each one, and a single locked container holds up all.
        # The labels are then only in ``attrs["Labels"]``.
        return self.client.containers.list(all=not running, filters=self._filter(id), sparse=True)

    def _container(self, id: str, n: int | None = None) -> Any:
        """The container of a turn; without ``n`` that of the latest."""

        found = {int(c.attrs["Labels"][LABEL_TURN]): c for c in self._containers(id)}
        n = max(found, default=0) if n is None else n
        if n not in found:
            raise SessionNotFound(f"no turn {n} of session {id}")
        return found[n]

    def _volumes(self, id: str) -> list[Any]:
        return self.client.volumes.list(filters=self._filter(id))

    def _claude_volume(self) -> str:
        """The volume with the CLI. Docker fills a new volume from the image; its name follows the image."""

        import docker

        try:
            image = self.client.images.get(self.claude_image)
        except docker.errors.ImageNotFound as e:
            raise ImageNotFound(f"image not found: {self.claude_image} (build it with compose.runner.yml)") from e
        name = f"ala-claude-{image.id.removeprefix('sha256:')[:16]}"
        ready = f"{name}-ready"  # an interrupted copy must not count
        have = {v.name for v in self.client.volumes.list(filters={"name": name})}
        if ready not in have:
            self.client.containers.run(image.id, ["true"], remove=True, network_mode="none",
                                       mounts=[docker.types.Mount("/opt/claude", name, type="volume")])
            self.client.volumes.create(ready)
        return name

    # -- the life of a session ----------------------------------------------
    def create(self, id: str, files_tar: bytes) -> None:
        import docker

        archive = repack_tar(files_tar)
        with self._lock(id):
            for kind in ("work", "state"):  # by name: also one of another installation is in the way
                try:
                    self.client.volumes.get(f"ala-session-{id}-{kind}")
                except docker.errors.NotFound:
                    continue
                raise Conflict(f"session exists: {id}")
            helper = None
            try:
                for kind in ("work", "state"):
                    self.client.volumes.create(f"ala-session-{id}-{kind}", labels=self._labels(id))
                helper = self.client.containers.create(
                    self.claude_image, ["true"], network_mode="none", mounts=self._mounts(id))
                helper.put_archive("/work", archive)
                helper.put_archive("/state", _tar({}))
            except BaseException as e:
                if helper is not None:
                    helper.remove(force=True)
                    helper = None
                self._delete(id)
                if isinstance(e, docker.errors.ImageNotFound):
                    raise ImageNotFound(f"image not found: {self.claude_image}") from e
                raise
            finally:
                if helper is not None:
                    helper.remove(force=True)

    @staticmethod
    def _mounts(id: str, read_only: bool = False) -> list[Any]:
        import docker

        return [docker.types.Mount(f"/{kind}", f"ala-session-{id}-{kind}", type="volume", read_only=read_only)
                for kind in ("work", "state")]

    def start(self, id: str, n: int, turn: Turn) -> None:
        import docker

        if turn.image not in self.allowlist:
            raise ImageNotAllowed(f"image not in allowlist: {turn.image!r}")
        env = validate_env(turn.env)
        with self._lock(id):
            if not self._volumes(id):
                raise SessionNotFound(f"no such session: {id}")
            mine = self._containers(id)
            if any(self._runs(c) for c in mine):
                raise Conflict("a turn of this session is running")
            if n <= max((int(c.attrs["Labels"][LABEL_TURN]) for c in mine), default=0):
                raise Conflict(f"turn {n} is over")
            self._ensure(turn.image)
            with self._starting:
                self._start(id, n, turn, env)

    @staticmethod
    def _runs(container: Any) -> bool:
        """Asked about this container itself: the listing still shows it for a moment after its end."""

        labels = container.attrs["Labels"]
        container.reload()
        running = container.status in ("running", "created")
        container.attrs["Labels"] = labels
        return running

    def _start(self, id: str, n: int, turn: Turn, env: dict[str, str]) -> None:
        import docker

        if len(self._containers(running=True)) >= self.max_running:
            raise Busy("too many running sessions")
        claude = docker.types.Mount("/opt/claude", self._claude_volume(), type="volume", read_only=True)
        container = None
        try:
            network = self._network(id)
            container = self.client.containers.create(
                turn.image, _argv(turn, n), name=f"ala-session-{id}-{n}", entrypoint=[], init=True,
                network=network.name, user=f"{SANDBOX_UID}:{SANDBOX_UID}", working_dir=WORKDIR, read_only=True,
                tmpfs={"/tmp": "size=512m,exec"}, mounts=[*self._mounts(id), claude], cap_drop=["ALL"],
                security_opt=["no-new-privileges"], mem_limit="2g", memswap_limit="2g", nano_cpus=int(2e9),
                ulimits=[docker.types.Ulimit(name="fsize", soft=MAX_FILE, hard=MAX_FILE)],
                pids_limit=512, runtime=self.runtime, stdin_open=False,
                # Readers count bytes from the start, so the log must not be rotated by a default of the
                # machine; no real turn gets near this size.
                log_config=docker.types.LogConfig(type="json-file", config={"max-size": "1g"}),
                labels=self._labels(id, **{LABEL_TURN: str(n), LABEL_DEADLINE: str(int(time.time()) + turn.timeout_s)}),
                environment={
                    **env, "HOME": HOME, "CLAUDE_CONFIG_DIR": f"{HOME}/claude", "ALA_STATE_DIR": HOME,
                    "ALA_PROMPT": f"{HOME}/turn-{n}.prompt", "ALA_MAX_AGENTS": str(turn.max_total),
                    "ANTHROPIC_BASE_URL": "http://gateway:8080", "ANTHROPIC_API_KEY": turn.token,
                    "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": str(turn.max_concurrent),
                    "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1",
                })
            container.put_archive("/state", _tar({f"turn-{n}.prompt": turn.prompt, f"turn-{n}.system": turn.system}))
            container.start()
        except BaseException:
            if container is not None:
                container.remove(force=True)
            self._drop_network(id)
            raise

    def _ensure(self, image: str) -> None:
        import docker

        try:
            self.client.images.get(image)
        except docker.errors.ImageNotFound:
            try:
                self.client.images.pull(image)
            except docker.errors.APIError as e:
                raise ImageNotFound(f"cannot pull image {image}: {e.explanation or e}") from e

    def _network(self, id: str) -> Any:
        name = f"ala-session-{id}"
        gateways = self.client.containers.list(filters={"label": f"{LABEL_GATEWAY}={self.space}"})
        if not gateways:
            raise Busy("the gateway is not running")
        self._drop_network(id)  # left behind by a killed start
        network = self.client.networks.create(
            name, driver="bridge", internal=True, labels=self._labels(id),
            # ``internal`` alone leaves the host reachable at the bridge's address on Linux.
            options={"com.docker.network.bridge.gateway_mode_ipv4": "isolated"})
        network.connect(gateways[0], aliases=["gateway"])
        return network

    def _drop_network(self, id: str) -> None:
        import docker

        for network in self.client.networks.list(filters=self._filter(id)):
            try:
                network.reload()
                for container in network.containers:
                    network.disconnect(container, force=True)
                # A stopped gateway is not in that list, and it could never start again without a network it
                # is still connected to.
                for gateway in self.client.containers.list(all=True, filters={"label": f"{LABEL_GATEWAY}={self.space}"}):
                    if network.name in gateway.attrs["NetworkSettings"]["Networks"]:
                        network.disconnect(gateway, force=True)
                network.remove()
            except docker.errors.NotFound:
                pass

    def stop(self, id: str) -> None:
        """End the running turn: SIGTERM, then SIGKILL. The files stay."""

        with self._lock(id):
            for c in self._containers(id, running=True):
                self._stop(c)
            self._drop_network(id)

    @staticmethod
    def _stop(container: Any) -> None:
        import docker

        try:
            container.stop(timeout=STOP_GRACE_S)
        except docker.errors.NotFound:
            pass

    def delete(self, id: str) -> None:
        with self._lock(id):
            self._delete(id)

    def _delete(self, id: str) -> None:
        import docker

        for c in self._containers(id):
            try:
                c.remove(force=True)
            except docker.errors.NotFound:
                pass
        self._drop_network(id)
        for v in self._volumes(id):
            v.remove(force=True)

    def sweep(self) -> None:
        """Turns past their time are stopped, networks nobody uses removed, and a gateway that was
        replaced is connected again. Works from what Docker holds, so also after a restart."""

        ids = {c.attrs["Labels"][LABEL] for c in self._containers(running=True)}
        ids |= {n.attrs["Labels"][LABEL] for n in self.client.networks.list(filters=self._filter())}
        for id in sorted(ids):
            try:
                with self._lock(id):
                    self._sweep(id)
            except Exception:  # noqa: BLE001 - the others still have to be looked after; tried again
                log.warning("session %s: sweep failed", id, exc_info=True)

    def _sweep(self, id: str) -> None:
        running = self._containers(id, running=True)
        for c in running:
            if time.time() >= int(c.attrs["Labels"][LABEL_DEADLINE]):
                log.warning("session %s: turn %s is out of time", id, c.attrs["Labels"][LABEL_TURN])
                self._stop(c)
                running = []
        if not running:
            return self._drop_network(id)
        gateways = self.client.containers.list(filters={"label": f"{LABEL_GATEWAY}={self.space}"})
        for network in self.client.networks.list(filters=self._filter(id)):
            network.reload()
            if gateways and gateways[0].id not in network.attrs["Containers"]:
                network.connect(gateways[0], aliases=["gateway"])

    # -- reading --------------------------------------------------------------
    def list(self) -> list[str]:
        return sorted({v.attrs["Labels"][LABEL] for v in self.client.volumes.list(filters=self._filter())})

    def status(self, id: str, n: int) -> dict[str, Any]:
        c = self._container(id, n)
        labels = c.attrs["Labels"]
        c.reload()
        state = c.attrs["State"]
        if state["Status"] in ("running", "created"):
            return {"state": "running", "deadline": int(labels[LABEL_DEADLINE])}
        return {
            "state": "exited", "exit_code": state["ExitCode"], "out_of_memory": state["OOMKilled"],
            "timed_out": _when(state["FinishedAt"]) >= int(labels[LABEL_DEADLINE]),
            "stderr": self._last_errors(c),
        }

    @staticmethod
    def _last_errors(container: Any) -> str:
        """The end of stderr, or its start when somebody wrote megabytes: a line can be of any length."""

        kept, total = b"", 0
        stream = container.logs(stdout=False, stderr=True, tail=50, stream=True, follow=False)
        for chunk in stream:
            kept = (kept + chunk)[-4000:]
            total += len(chunk)
            if total > MAX_NOTES:
                break
        stream.close()
        return kept.decode("utf-8", "replace")

    def output(self, id: str, n: int, offset: int) -> Iterator[bytes]:
        """The turn's output from byte ``offset`` on, until it ends."""

        stream = self._container(id, n).logs(stdout=True, stderr=False, stream=True, follow=True)

        def rest(skip: int) -> Iterator[bytes]:
            try:
                for chunk in stream:
                    if skip >= len(chunk):
                        skip -= len(chunk)
                        continue
                    yield chunk[skip:]
                    skip = 0
            finally:
                stream.close()

        return rest(offset)

    def _read(self, id: str, argv: list[str], limit: int) -> Iterator[bytes]:
        """The output of a command of ours that sees the session's volumes read-only; it breaks off when it
        is longer than ``limit``."""

        if not self._volumes(id):
            raise SessionNotFound(f"no such session: {id}")
        helper = self.client.containers.run(
            self.claude_image, [str(READ_TIMEOUT_S)], entrypoint=["sleep"], detach=True, auto_remove=True,
            name=f"ala-read-{uuid.uuid4().hex}", labels={LABEL_READER: self.space}, network_mode="none",
            user=f"{SANDBOX_UID}:{SANDBOX_UID}", read_only=True, mounts=self._mounts(id, read_only=True), cap_drop=["ALL"],
            security_opt=["no-new-privileges"], mem_limit="256m", nano_cpus=int(1e9), pids_limit=32)

        def chunks() -> Iterator[bytes]:
            total = 0
            try:
                run = self.client.api.exec_create(helper.id, argv, stderr=False)["Id"]
                for chunk in self.client.api.exec_start(run, stream=True):
                    total += len(chunk)
                    if total > limit:
                        raise RuntimeError(f"session {id}: more than {limit} bytes")
                    yield chunk
                if code := self.client.api.exec_inspect(run)["ExitCode"]:
                    raise RuntimeError(f"session {id}: reading ended with {code}")
            finally:
                self._remove(helper)

        return chunks()

    @staticmethod
    def _remove(container: Any) -> None:
        import docker

        try:
            container.remove(force=True)
        except docker.errors.APIError as e:
            if e.status_code not in (404, 409):  # gone, or on its way (``auto_remove``)
                raise

    def files(self, id: str) -> Iterator[bytes]:
        """The project copy as a tar (``src/...``). Its content is Claude's: the reader checks every entry.
        An answer that breaks off is not the project."""

        return self._read(id, ["tar", "-C", "/work", "-cf", "-", "src"], MAX_EXPORT)

    def notes(self, id: str) -> bytes | None:
        """``notes.json`` if the session wrote one (plan S14): a plain file that is not too large."""

        path = f"{HOME}/notes.json"
        test = f'[ -f "$0" ] && [ ! -L "$0" ] && [ -r "$0" ] || exit 0; head -c {MAX_NOTES + 1} "$0"'
        notes = b"".join(self._read(id, ["sh", "-c", test, path], MAX_NOTES + 1))
        return notes if 0 < len(notes) <= MAX_NOTES else None


# -- routes ---------------------------------------------------------------------
router = APIRouter(prefix="/v1/sessions", dependencies=[Depends(require_token)])


def get_sessions(request: Request) -> SessionManager:
    return request.app.state.sessions()


def _id(id: str) -> str:
    if not ID_RE.fullmatch(id):
        raise HTTPException(422, "invalid session id")
    return id


def _call(work: Any, *args: Any) -> Any:
    import docker
    import requests

    try:
        return work(*args)
    except SandboxError as e:
        raise HTTPException(e.status, str(e)) from e
    except (docker.errors.DockerException, requests.RequestException) as e:  # the latter: no answer in time
        raise HTTPException(DockerUnavailable.status, f"docker error: {e}") from e


@router.get("")
def list_sessions(m: SessionManager = Depends(get_sessions)) -> list[str]:
    return _call(m.list)


@router.put("/{id}", status_code=201)
def create_session(id: str = Depends(_id), files: UploadFile = File(...), m: SessionManager = Depends(get_sessions)) -> dict[str, str]:
    data = files.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "upload too large")
    _call(m.create, id, data)
    return {"id": id}


@router.delete("/{id}", status_code=204)
def delete_session(id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> Response:
    _call(m.delete, id)
    return Response(status_code=204)


@router.post("/{id}/turns/{n}", status_code=201)
def start_turn(n: int, turn: Turn, id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> dict[str, Any]:
    _call(m.start, id, n, turn)
    return {"id": id, "turn": n}


@router.get("/{id}/turns/{n}")
def turn_status(n: int, id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> dict[str, Any]:
    return _call(m.status, id, n)


@router.get("/{id}/turns/{n}/output")
def turn_output(n: int, offset: int = 0, id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> StreamingResponse:
    return StreamingResponse(_call(m.output, id, n, max(0, offset)), media_type="application/x-ndjson")


@router.post("/{id}/stop", status_code=204)
def stop_turn(id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> Response:
    _call(m.stop, id)
    return Response(status_code=204)


@router.get("/{id}/files")
def session_files(id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> StreamingResponse:
    return StreamingResponse(_call(m.files, id), media_type="application/x-tar")


@router.get("/{id}/notes")
def session_notes(id: str = Depends(_id), m: SessionManager = Depends(get_sessions)) -> Response:
    notes = _call(m.notes, id)
    return Response(notes or b"", media_type="application/json", status_code=200 if notes else 204)
