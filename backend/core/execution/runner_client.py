"""Clients for the runner service (execution-station plan E1/E7).

``Runner`` is the protocol the run station uses: ``create`` a sandbox workspace from a tar,
``exec`` commands in it, ``delete`` it. ``RemoteRunner`` talks HTTP to the runner service;
``FakeRunner`` is an in-process stand-in for tests and demos (RUNNER_MODE=fake).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx

import config

MAX_OUTPUT_BYTES = 1024 * 1024


class RunnerError(Exception):
    """Base class; the message is readable and goes into the run report."""


class RunnerUnavailable(RunnerError):
    """The runner cannot be used right now (down, wrong token, busy, internal error)."""


class RunnerRejected(RunnerError):
    """The runner refused the request (image not allowed, invalid spec, upload too large)."""


@dataclass
class ExecResult:
    exit_code: int
    output: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    truncated: bool = False


class Runner(Protocol):
    def create(
        self, image: str, env: dict[str, str], tar: bytes, ttl_s: int = 600, label: str | None = None
    ) -> str: ...

    def exec(
        self, workspace_id: str, argv: list[str], timeout_s: int = 120,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
    ) -> ExecResult: ...

    def delete(self, workspace_id: str) -> None: ...


# ---------------------------------------------------------------------------
# Remote
# ---------------------------------------------------------------------------

# Creating may wait for a free slot (runner queue timeout 900 s) and for an image pull.
CREATE_TIMEOUT_S = 1200.0


class RemoteRunner:
    # ``create`` takes ``owner``: the runner first removes the sandbox the same owner still has, left
    # behind by a backend that was killed (it would hold one of the few places until its TTL).
    takes_owner = True

    def __init__(self, url: str, token_file: str, client: httpx.Client | None = None) -> None:
        if not url:
            raise RunnerUnavailable("RUNNER_URL 沒有設定")
        self.url = url.rstrip("/")
        self.token_file = token_file
        self._client = client or httpx.Client()

    # -- helpers --

    def _headers(self) -> dict[str, str]:
        try:
            with open(self.token_file, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as e:
            raise RunnerUnavailable(f"讀不到 runner 的 token 檔（{self.token_file}）：{e.strerror or e}") from e
        if not token:
            raise RunnerUnavailable(f"runner 的 token 檔是空的：{self.token_file}")
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def _detail(resp: httpx.Response) -> str:
        try:
            d = resp.json().get("detail")
            if d:
                return str(d)
        except Exception:  # noqa: BLE001
            pass
        return (resp.text or "")[:200] or f"HTTP {resp.status_code}"

    def _raise_for(self, resp: httpx.Response) -> None:
        code = resp.status_code
        if code < 400:
            return
        detail = self._detail(resp)
        if code == 401:
            raise RunnerUnavailable("runner 認證失敗（token 不符），請確認 runner-secret 設定")
        if code in (403, 404, 413, 422):
            raise RunnerRejected(f"runner 拒絕了請求：{detail}")
        raise RunnerUnavailable(f"runner 無法處理請求（HTTP {code}）：{detail}")

    def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {**self._headers(), **kw.pop("headers", {})}
        try:
            return self._client.request(method, self.url + path, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise RunnerUnavailable(f"連不上 runner（{self.url}）：{e.__class__.__name__}") from e

    # -- protocol --

    def create(self, image, env, tar, ttl_s=600, label=None, owner=None) -> str:
        spec = json.dumps({"image": image, "env": env, "ttl_s": ttl_s, **({"owner": owner} if owner else {})})
        resp = self._request(
            "POST", "/v1/workspaces",
            data={"spec": spec}, files={"files": ("workspace.tar", tar, "application/x-tar")},
            timeout=httpx.Timeout(CREATE_TIMEOUT_S, connect=5.0),
        )
        self._raise_for(resp)
        try:
            return str(resp.json()["id"])
        except (ValueError, KeyError, TypeError) as e:
            raise RunnerUnavailable("runner 回應格式不正確") from e

    def exec(self, workspace_id, argv, timeout_s=120, max_output_bytes=MAX_OUTPUT_BYTES) -> ExecResult:
        headers = self._headers()
        # The runner enforces timeout_s itself; the HTTP read timeout only guards a dead connection.
        timeout = httpx.Timeout(timeout_s + 30.0, connect=5.0)
        body = {"argv": argv, "timeout_s": timeout_s, "max_output_bytes": max_output_bytes}
        try:
            with self._client.stream(
                "POST", f"{self.url}/v1/workspaces/{workspace_id}/exec",
                json=body, headers=headers, timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    self._raise_for(resp)
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError as e:
                        raise RunnerUnavailable("runner 回傳了無法解析的事件") from e
                    kind = ev.get("type")
                    if kind == "error":
                        raise RunnerUnavailable(f"runner 執行時發生錯誤：{ev.get('message', '')}")
                    if kind == "exited":
                        return ExecResult(
                            exit_code=int(ev.get("exit_code", -1)),
                            output=str(ev.get("output", "")),
                            duration_ms=int(ev.get("duration_ms", 0)),
                            timed_out=bool(ev.get("timed_out", False)),
                            truncated=bool(ev.get("truncated", False)),
                        )
        except httpx.HTTPError as e:
            raise RunnerUnavailable(f"與 runner 的連線中斷：{e.__class__.__name__}") from e
        raise RunnerUnavailable("runner 的回應在指令結束前就中斷了")

    def delete(self, workspace_id: str) -> None:
        resp = self._request("DELETE", f"/v1/workspaces/{workspace_id}", timeout=30.0)
        if resp.status_code == 404:
            return
        self._raise_for(resp)

    def health(self) -> dict[str, Any]:
        resp = self._request("GET", "/health", timeout=5.0)
        self._raise_for(resp)
        return resp.json()


# ---------------------------------------------------------------------------
# Fake
# ---------------------------------------------------------------------------


@dataclass
class FakeRunner:
    """Everything passes by default. With ``fail_first`` the first command of the first workspace
    of each ``label`` (task) fails once, so a run shows a rework and then passes.

    ``step_delay_ms`` is the pacing of the Mock mode (None = MOCK_STEP_DELAY_MS). ``script`` may
    return an ``ExecResult`` for an argv to override the default answer."""

    fail_first: bool | None = None
    step_delay_ms: int | None = None
    script: Callable[[list[str]], ExecResult | None] | None = None
    created: list[dict[str, Any]] = field(default_factory=list)
    execs: list[tuple[str, list[str]]] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _seen_labels: set[str] = field(default_factory=set, repr=False)
    _fail_ws: set[str] = field(default_factory=set, repr=False)
    _failed_ws: set[str] = field(default_factory=set, repr=False)
    _live: set[str] = field(default_factory=set, repr=False)

    def _fail_enabled(self) -> bool:
        return config.is_fake_runner_fail_first() if self.fail_first is None else self.fail_first

    def create(self, image, env, tar, ttl_s=600, label=None) -> str:
        with self._lock:
            ws_id = f"fake-{len(self.created) + 1}"
            self.created.append({"id": ws_id, "image": image, "env": dict(env), "tar": tar, "label": label})
            self._live.add(ws_id)
            key = label or ""
            if self._fail_enabled() and key not in self._seen_labels:
                self._fail_ws.add(ws_id)
            self._seen_labels.add(key)
        return ws_id

    def exec(self, workspace_id, argv, timeout_s=120, max_output_bytes=MAX_OUTPUT_BYTES) -> ExecResult:
        with self._lock:
            if workspace_id not in self._live:
                raise RunnerRejected(f"runner 拒絕了請求：workspace not found: {workspace_id}")
            self.execs.append((workspace_id, list(argv)))
            fail = workspace_id in self._fail_ws and workspace_id not in self._failed_ws
            if fail:
                self._failed_ws.add(workspace_id)
        delay = config.get_mock_step_delay_ms() if self.step_delay_ms is None else self.step_delay_ms
        if delay > 0:
            time.sleep(delay / 1000)
        if self.script is not None:
            custom = self.script(list(argv))
            if custom is not None:
                return custom
        if fail:
            return ExecResult(exit_code=1, output="./main.go:3:1: syntax error: unexpected EOF (fake runner)\n", duration_ms=5)
        return ExecResult(exit_code=0, output="", duration_ms=5)

    def delete(self, workspace_id: str) -> None:
        with self._lock:
            self._live.discard(workspace_id)
            self.deleted.append(workspace_id)

    @property
    def live(self) -> set[str]:
        return set(self._live)


def build_runner() -> Runner | None:
    """The runner for the configured ``RUNNER_MODE``; ``None`` when execution is off."""

    mode = config.get_runner_mode()
    if mode == "remote":
        return RemoteRunner(config.get_runner_url(), config.get_runner_token_file())
    if mode == "fake":
        return FakeRunner()
    return None
