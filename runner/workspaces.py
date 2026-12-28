"""/v1/workspaces routes (plan E7)."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from auth import require_token
from sandbox import (MAX_EXEC_TIMEOUT_S, MAX_OUTPUT_BYTES, MAX_TAR_BYTES, MIN_OUTPUT_BYTES, BadRequest,
                     SandboxError, SandboxManager, WorkspaceNotFound)

router = APIRouter(prefix="/v1", dependencies=[Depends(require_token)])
_lock = threading.Lock()
MAX_UPLOAD = MAX_TAR_BYTES + 8 * 1024 * 1024  # tar headers/padding on top of the payload limit


def get_manager(request: Request) -> SandboxManager:
    app = request.app
    with _lock:
        mgr = getattr(app.state, "sandbox", None)
        if mgr is None:
            mgr = SandboxManager(app.state.docker_factory(), app.state.image_allowlist,
                                 runtime=os.environ.get("RUNNER_RUNTIME"),
                                 max_workspaces=app.state.max_workspaces,
                                 queue_timeout_s=app.state.queue_timeout_s)
            app.state.sandbox = mgr
    return mgr


def to_http(e: SandboxError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


@router.post("/workspaces", status_code=201)
def create_workspace(spec: str = Form(...), files: UploadFile = File(...),
                     mgr: SandboxManager = Depends(get_manager)) -> dict[str, Any]:
    try:
        parsed = json.loads(spec)
        if not isinstance(parsed, dict):
            raise ValueError("spec must be a JSON object")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid spec: {e}") from e
    data = files.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="upload too large")
    try:
        ws_id = mgr.create(parsed.get("image"), parsed.get("env"), parsed.get("ttl_s", 600), data,
                           parsed.get("owner"))
    except SandboxError as e:
        raise to_http(e) from e
    return {"id": ws_id}


@router.delete("/workspaces/{ws_id}", status_code=204)
def delete_workspace(ws_id: str, mgr: SandboxManager = Depends(get_manager)) -> Response:
    try:
        mgr.delete(ws_id)
    except WorkspaceNotFound:
        pass
    except BadRequest as e:
        raise to_http(e) from e
    except SandboxError as e:
        raise to_http(e) from e
    return Response(status_code=204)


class ExecRequest(BaseModel):
    argv: list[str] = Field(min_length=1, max_length=32)
    timeout_s: int = Field(default=120, ge=1, le=MAX_EXEC_TIMEOUT_S)
    max_output_bytes: int = Field(default=MAX_OUTPUT_BYTES, ge=MIN_OUTPUT_BYTES, le=MAX_OUTPUT_BYTES)


@router.post("/workspaces/{ws_id}/exec")
def exec_in_workspace(ws_id: str, body: ExecRequest,
                      mgr: SandboxManager = Depends(get_manager)) -> StreamingResponse:
    if any(not a for a in body.argv):
        raise HTTPException(status_code=422, detail="argv entries must be non-empty strings")
    try:
        events: Iterator[dict[str, Any]] = mgr.prepare_exec(
            ws_id, body.argv, body.timeout_s, body.max_output_bytes)
    except SandboxError as e:
        raise to_http(e) from e

    def ndjson() -> Iterator[bytes]:
        for ev in events:
            yield (json.dumps(ev, ensure_ascii=False) + "\n").encode()

    return StreamingResponse(ndjson(), media_type="application/x-ndjson")
