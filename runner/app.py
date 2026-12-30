"""Runner service entry point (plan E7). Only this service may talk to Docker."""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI

from auth import DEFAULT_TOKEN_FILE, load_or_create_token, require_token
from sandbox import SandboxManager
from sessions import SWEEP_S, SessionManager
from sessions import router as sessions_router
from workspaces import router as workspaces_router

log = logging.getLogger("runner")


# Images of the backend's built-in templates (backend/core/execution/templates.py); a test keeps
# the two lists in sync. RUNNER_IMAGE_ALLOWLIST only adds to them.
BUILTIN_IMAGES = [
    "golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34",
    "ala-sandbox-java:21-1",  # built locally by compose.runner.yml (runner/images/java)
    # The same for the other languages (runner/images/<folder>, backend/core/execution/languages.py).
    "ala-sandbox-python:3.13-1",
    "ala-sandbox-node:24-1",
    "ala-sandbox-rust:1.100-1",
    "ala-sandbox-cpp:12-1",
    "ala-sandbox-php:8.4-1",
    "ala-sandbox-dotnet:10-1",
    "ruby:3.4-slim-bookworm@sha256:1485de241ece6ca3bab3b2c89c5ada167037b49c2e0ffa69e444bd2edba9c97c",
]


def _env_allowlist() -> list[str]:
    raw = os.environ.get("RUNNER_IMAGE_ALLOWLIST", "")
    extra = [s.strip() for s in raw.split(",") if s.strip()]
    return BUILTIN_IMAGES + [i for i in extra if i not in BUILTIN_IMAGES]


def _default_docker_client() -> Any:
    import docker

    return docker.from_env()


async def sweep(app: FastAPI) -> None:
    """Keeps the sessions' time limits, also those started before a restart of this service."""
    while True:
        try:
            await asyncio.to_thread(lambda: app.state.sessions().sweep())
        except Exception:  # noqa: BLE001 - Docker may be down; tried again
            log.warning("session sweep failed", exc_info=True)
        await asyncio.sleep(SWEEP_S)


def create_app(
    token_path: str | None = None,
    docker_client_factory: Callable[[], Any] | None = None,
    image_allowlist: list[str] | None = None,
    max_workspaces: int | None = None,
    queue_timeout_s: float | None = None,
    max_sessions: int | None = None,
    session_space: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Remove sandboxes left behind by a previous run (plan E7, spec R10).
        try:
            await asyncio.to_thread(lambda: SandboxManager(
                app.state.docker_factory(), app.state.image_allowlist).cleanup_stale())
        except Exception:  # noqa: BLE001 - Docker may be down; /health reports it
            log.warning("start-up cleanup skipped: Docker unavailable", exc_info=True)
        sweeper = asyncio.create_task(sweep(app))
        yield
        sweeper.cancel()

    app = FastAPI(title="ala-runner", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.token = load_or_create_token(
        token_path or os.environ.get("RUNNER_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    app.state.docker_factory = docker_client_factory or _default_docker_client
    app.state.image_allowlist = image_allowlist if image_allowlist is not None else _env_allowlist()
    app.state.max_workspaces = max_workspaces or int(os.environ.get("RUNNER_MAX_WORKSPACES", "3"))
    app.state.queue_timeout_s = queue_timeout_s or float(os.environ.get("RUNNER_QUEUE_TIMEOUT_S", "900"))

    managers: list[SessionManager] = []  # made on first use: Docker may be down at start-up
    managers_lock = threading.Lock()

    def sessions() -> SessionManager:
        with managers_lock:
            if not managers:
                managers.append(SessionManager(
                    app.state.docker_factory(), app.state.image_allowlist,
                    session_space or os.environ.get("RUNNER_SPACE", "ala"),
                    max_sessions or int(os.environ.get("RUNNER_MAX_SESSIONS", "3")),
                    runtime=os.environ.get("RUNNER_RUNTIME") or None))
            return managers[0]

    app.state.sessions = sessions

    # Every route (including /health) requires the shared token.
    api = APIRouter(dependencies=[Depends(require_token)])

    @api.get("/health")
    def health() -> dict[str, Any]:
        # Sync def on purpose: FastAPI runs it in a worker thread; the Docker SDK blocks.
        try:
            client = app.state.docker_factory()
            client.ping()
            present = []
            for ref in app.state.image_allowlist:
                try:
                    client.images.get(ref)
                    present.append(ref)
                except Exception:  # noqa: BLE001 - not pulled yet / not found
                    pass
            return {"status": "ok", "docker": True, "images": present}
        except Exception:  # noqa: BLE001 - daemon unreachable
            return {"status": "degraded", "docker": False, "images": []}

    app.include_router(api)
    app.include_router(workspaces_router)
    app.include_router(sessions_router)
    return app


def get_app() -> FastAPI:  # uvicorn --factory app:get_app
    return create_app()
