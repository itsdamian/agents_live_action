"""Runner service entry point (plan E7). Only this service may talk to Docker."""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, FastAPI

from auth import DEFAULT_TOKEN_FILE, load_or_create_token, require_token


def _env_allowlist() -> list[str]:
    raw = os.environ.get("RUNNER_IMAGE_ALLOWLIST", "")
    return [s.strip() for s in raw.split(",") if s.strip()]


def _default_docker_client() -> Any:
    import docker

    return docker.from_env()


def create_app(
    token_path: str | None = None,
    docker_client_factory: Callable[[], Any] | None = None,
    image_allowlist: list[str] | None = None,
) -> FastAPI:
    app = FastAPI(title="ala-runner", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = load_or_create_token(
        token_path or os.environ.get("RUNNER_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    app.state.docker_factory = docker_client_factory or _default_docker_client
    app.state.image_allowlist = image_allowlist if image_allowlist is not None else _env_allowlist()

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
    app.include_router(APIRouter(prefix="/v1", dependencies=[Depends(require_token)]))
    return app


def get_app() -> FastAPI:  # uvicorn --factory app:get_app
    return create_app()
