"""Execution station REST endpoints (execution-station plan E5, section "Data Model / API Changes").

* ``GET /api/execution/templates`` -- the built-in templates, one per language.
* ``GET /api/projects/{p}/execution`` -- ``{"settings", "runner": {"mode", "ok"}, "images", "run_seats"}``.
* ``PUT /api/projects/{p}/execution`` -- replace the project's settings (the whole object). Since
  plan 10.2a these are the master switch (``enabled``) and the defaults every run agent follows unless
  it has its own.
* ``GET /api/projects/{p}/agents/{id}/execution`` -- a run agent's own settings (or ``null``), whether
  it follows the project's, and what it really runs with.
* ``PUT /api/projects/{p}/agents/{id}/execution`` -- set a run agent's own settings (the whole object,
  ``enabled`` ignored) or ``null`` to follow the project's again. 200/202/404/409/422 as above.

``PUT`` answers 200 (``effective: "now"``) when the line is idle and 202 (``"next_task"``) while a
task is in flight; 422 for invalid settings (``errors`` lists the fields), 409 when writing is not
possible (needs ``PIPELINE_ENGINE=langgraph`` and ``TASK_STORE=db``), when enabling with
``RUNNER_MODE=off``, or when disabling while a run seat is still on the roster. Errors are
``{"detail": <Traditional Chinese>, "errors"?: [...]}``, like the agents endpoints.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from api.agents import _STATUS, _error, _guarded, _json_body, _runtime_for
from core.execution import templates

router = APIRouter(prefix="/api", tags=["execution"])


@router.get("/execution/templates")
def list_templates() -> dict:
    return {"templates": templates.list_templates()}


@router.get("/projects/{project_id}/execution")
async def get_execution(project_id: str, request: Request):
    runtime, missing = await _runtime_for(request, project_id)
    if missing is not None:
        return missing
    return await runtime.execution_overview(project_id)


@router.put("/projects/{project_id}/execution")
async def put_execution(project_id: str, request: Request):
    runtime, missing = await _runtime_for(request, project_id)
    if missing is not None:
        return missing

    async def call():
        return await runtime.update_execution(project_id, await _json_body(request))

    result, error = await _guarded(call)
    if error is not None:
        return error
    overview, effective = result
    return JSONResponse(status_code=_STATUS[effective], content={**overview, "effective": effective})


@router.get("/projects/{project_id}/agents/{agent_id}/execution")
async def get_agent_execution(project_id: str, agent_id: str, request: Request):
    runtime, missing = await _runtime_for(request, project_id)
    if missing is not None:
        return missing

    async def call():
        return await runtime.agent_execution(project_id, agent_id)

    result, error = await _guarded(call)
    return error if error is not None else result


@router.put("/projects/{project_id}/agents/{agent_id}/execution")
async def put_agent_execution(project_id: str, agent_id: str, request: Request):
    runtime, missing = await _runtime_for(request, project_id)
    if missing is not None:
        return missing

    async def call():
        return await runtime.update_agent_execution(project_id, agent_id, await _json_body(request))

    result, error = await _guarded(call)
    if error is not None:
        return error
    view, effective = result
    return JSONResponse(status_code=_STATUS[effective], content={**view, "effective": effective})
