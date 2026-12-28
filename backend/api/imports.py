"""Import REST endpoints (live-action-hud plan sections 7.2 and 8).

* ``GET /api/imports/local-dirs`` -- ``{"enabled", "dirs"}``: the folders below ``IMPORT_ROOT``.
* ``POST /api/imports`` -- ``{"project_id", "source": {"type": "local", "path"} | {"type": "github",
  "url", "ref"?}}`` -> 202 ``{"import_id"}``; 422 for a source or id that is not acceptable, 409 when
  the id is taken, ``IMPORT_ROOT`` is not set (local only) or the server runs without a database.
* ``GET /api/imports/{id}`` -- ``{"status", "project_id", "stats", "error"?}``.

Progress is also pushed to every WebSocket client as ``import:progress``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.agents import _error, _guarded, _json_body
from api.projects import get_runtime
from core.import_service import ImportRefused

router = APIRouter(prefix="/api/imports", tags=["imports"])

_NO_DATABASE = "匯入專案需要資料庫模式（TASK_STORE=db）。"


@router.get("/local-dirs")
async def local_dirs(request: Request):
    service = get_runtime(request).imports
    return {"enabled": False, "dirs": []} if service is None else await service.local_dirs()


@router.post("", status_code=202)
async def start_import(request: Request):
    service = get_runtime(request).imports
    if service is None:
        return _error(409, _NO_DATABASE)
    body, error = await _guarded(lambda: _json_body(request))
    if error is not None:
        return error
    try:
        return {"import_id": await service.start(body)}
    except ImportRefused as exc:
        return _error(exc.status, exc.detail)


@router.get("/{import_id}")
async def get_import(import_id: str, request: Request):
    service = get_runtime(request).imports
    record = None if service is None else await service.get(import_id)
    if record is None:
        return _error(404, "找不到這次匯入。")
    body = {"status": record.status, "project_id": record.project_id, "stats": record.stats}
    return body if record.error is None else {**body, "error": record.error}
