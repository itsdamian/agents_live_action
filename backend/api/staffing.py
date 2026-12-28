"""Staffing REST endpoints (live-action-hud plan sections 7.2 and 8).

* ``GET /api/projects/{p}/staffing`` -- ``{"proposal_id"}``: the unfinished proposal, or ``null``.
* ``POST /api/projects/{p}/staffing`` -- start working one out: 202 ``{"proposal_id"}``; 409 while
  another is unfinished (with its ``proposal_id``) or while the budget is paused.
* ``GET /api/projects/{p}/staffing/{id}`` -- ``{"proposal_id", "status", "phase", "proposal", "errors",
  "fallback"}``.
* ``POST /api/projects/{p}/staffing/{id}/decision`` -- ``{"action": "accept" | "reject", "proposal"?}``:
  200 with the new state, ``effective`` and ``decision_used`` (false: an earlier decision had already
  taken effect); 422 with ``errors`` when the changed proposal is not
  acceptable (it goes on waiting); 409 when it is not waiting or is being decided right now.

Needs ``PIPELINE_ENGINE=langgraph`` and ``TASK_STORE=db`` (409 otherwise), like every roster change.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from api.agents import _error, _guarded, _json_body, _runtime_for

router = APIRouter(prefix="/api/projects/{project_id}/staffing", tags=["staffing"])


async def _staffing(request: Request, project_id: str, call):
    runtime, missing = await _runtime_for(request, project_id)
    if missing is not None:
        return missing
    service, error = await _guarded(lambda: runtime.staffing_service(project_id))
    if error is not None:
        return error
    from core.staffing_service import StaffingRefused  # loads langgraph; the legacy engine was refused above

    try:
        result, error = await _guarded(lambda: call(runtime, service))
    except StaffingRefused as exc:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail, **exc.extra})
    return error if error is not None else result


@router.get("")
async def open_proposal(project_id: str, request: Request):
    async def call(runtime, service):
        return {"proposal_id": await service.open_id(project_id)}

    return await _staffing(request, project_id, call)


@router.post("", status_code=202)
async def start(project_id: str, request: Request):
    async def call(runtime, service):
        if runtime.is_budget_paused(project_id):
            return _error(409, "預算已經用完，暫停中，不能評估編制。")
        return {"proposal_id": await service.start(project_id)}

    return await _staffing(request, project_id, call)


@router.get("/{proposal_id}")
async def get_proposal(project_id: str, proposal_id: str, request: Request):
    async def call(runtime, service):
        return await service.view(project_id, proposal_id) or _error(404, "找不到這份提案。")

    return await _staffing(request, project_id, call)


@router.post("/{proposal_id}/decision")
async def decide(project_id: str, proposal_id: str, request: Request):
    async def call(runtime, service):
        return await service.decide(project_id, proposal_id, await _json_body(request))

    return await _staffing(request, project_id, call)
