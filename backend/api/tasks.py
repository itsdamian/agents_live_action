"""Task REST endpoints.

* ``GET /api/projects/{project_id}/tasks`` — the project's tasks parsed from
  ``tasks.yaml`` and ``TODO.md`` (Requirements 1.3, 5.1, 5.3).
* ``POST /api/projects/{project_id}/tasks`` — create a task from the UI. The
  task is appended to ``tasks.yaml`` (the file stays the single source of
  truth) and the running TaskWatcher enqueues it into the pipeline exactly as
  if it had been added by hand (Requirement 5.4).
* ``GET /api/projects/{project_id}/tasks/{task_id}`` — full detail for one
  task: its stored fields plus the per-station outputs (pm/swe/qa) rebuilt from
  its deliverables, a status history derived from its log files, and links to
  its logs and deliverables (task 15).
* ``GET /api/projects/{project_id}/tasks/{task_id}/logs`` — the task's agent
  log files with metadata and contents (Requirements 9.1, 9.2).
* ``GET /api/projects/{project_id}/tasks/{task_id}/logs/{filename}`` — the raw
  contents of a single log file.
* ``GET /api/projects/{project_id}/tasks/{task_id}/deliverables`` — list the
  files produced for a task, each with a download URL.
* ``GET /api/projects/{project_id}/tasks/{task_id}/deliverables/{filename}`` —
  download a single deliverable file.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from fastapi.responses import PlainTextResponse

from api.projects import get_runtime
from core.deliverables import (
    list_deliverables,
    read_agent_outputs,
    read_station_outputs,
    resolve_deliverable,
)
from core.runtime import ProjectInitFailedError
from core.session.changes import ChangesError, Conflict, Outdated
from core.session.notes import NoteError, NoteGone, Pick
from core.session.space import SpaceError
from core.task_logs import list_task_logs, resolve_task_log
from core.task_watcher import append_task
from models.lineup import DEFAULT_PIPELINE_ID
from models.task import Approval, Priority

router = APIRouter(prefix="/api", tags=["tasks"])


class NewTaskRequest(BaseModel):
    """Payload for creating a task from the frontend."""

    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    priority: Priority = Priority.MEDIUM
    # When the pipeline must pause for a human: never, after SWE, or after QA passes.
    approval: Approval = Approval.NONE
    # The line the task runs on (live-action-hud plan 10.1); none = the lines' rules decide.
    pipeline: str | None = Field(default=None, min_length=1, max_length=24)


class NotePick(BaseModel):
    id: int
    text: str | None = None  # the user's own wording


class ApproveRequest(BaseModel):
    """Session lines: which of the lead's proposals go into the project notes; the others keep waiting."""

    notes: list[NotePick] = Field(default_factory=list, max_length=40)
    # ``revision`` of the changes the user looked at: ``409`` when there are newer ones.
    revision: str | None = None


class RejectRequest(BaseModel):
    """Payload for rejecting a task paused at an approval gate (task 17)."""

    note: str = ""
    # Session lines: what the task may cost from now on, in all.
    budget_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)


@router.get("/projects/{project_id}/tasks")
def list_tasks(project_id: str, request: Request) -> dict:
    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")
    tasks = (
        runtime.run_on_loop(runtime.list_tasks_db(project_id))
        if runtime.task_store == "db"
        else runtime.load_tasks(project_id)
    )
    return {"tasks": [t.model_dump(mode="json") for t in tasks]}


@router.post("/projects/{project_id}/tasks", status_code=201)
def create_task(project_id: str, payload: NewTaskRequest, request: Request) -> dict:
    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")
    try:
        if runtime.task_store == "db":
            # DB mode: straight into the database and the queue; tasks.yaml is never touched.
            task = runtime.run_on_loop(
                runtime.create_task(
                    project_id, payload.title, payload.description, payload.priority, payload.approval,
                    pipeline_id=payload.pipeline,
                )
            )
        else:
            if payload.pipeline not in (None, DEFAULT_PIPELINE_ID):
                raise ValueError(f"檔案模式只有一條線（{DEFAULT_PIPELINE_ID}），沒有這條線：{payload.pipeline}")
            task = append_task(
                runtime.project_path(project_id),
                title=payload.title,
                description=payload.description,
                priority=payload.priority,
                approval=payload.approval,
            )
    except ProjectInitFailedError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"task": task.model_dump(mode="json")}


@router.get("/projects/{project_id}/tasks/export")
async def export_tasks(project_id: str, request: Request) -> Response:
    """DB mode: the project's tasks as a ``tasks.yaml`` document (download).

    The database is the source of truth, so this is how to get a file back out. It must be
    declared before ``/tasks/{task_id}``, which would otherwise swallow ``export``.
    """

    runtime = get_runtime(request)
    # ensure_project reads the project folder (agent configs): keep that file I/O off the loop.
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    if runtime.task_store != "db":
        raise HTTPException(
            status_code=409,
            detail="匯出任務需要 TASK_STORE=db；檔案模式下 tasks.yaml 本身就是那個檔案",
        )
    # The runtime lives on the app's event loop (started in the lifespan), so await it directly.
    tasks = await runtime.list_tasks_db(project_id)
    entries = []
    for task in tasks:
        entry = {
            "id": task.id,
            "title": task.title,
            "description": task.description,
            "priority": task.priority.value,
            "status": task.status.value,
            "created_at": task.created_at.isoformat(),
            "updated_at": task.updated_at.isoformat(),
        }
        if task.approval is not Approval.NONE:
            entry["approval"] = task.approval.value
        if task.max_reworks != 3:
            entry["max_reworks"] = task.max_reworks
        entries.append(entry)
    body = yaml.safe_dump({"tasks": entries}, allow_unicode=True, sort_keys=False)
    return Response(
        content=body,
        media_type="application/yaml",
        headers={"Content-Disposition": 'attachment; filename="tasks.yaml"'},
    )


@router.post("/projects/{project_id}/tasks/{task_id}/rerun", status_code=202)
async def rerun_task(project_id: str, task_id: str, request: Request) -> dict:
    """DB mode: run a done or failed task again (it goes back to pending and is enqueued).

    ``409`` unless the task is done or failed, or when not in DB mode.
    """

    runtime = get_runtime(request)
    # ensure_project reads the project folder (agent configs): keep that file I/O off the loop.
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    if runtime.task_store != "db":
        raise HTTPException(status_code=409, detail="重跑任務需要 TASK_STORE=db")
    try:
        # The runtime lives on the app's event loop (started in the lifespan), so await it directly.
        task = await runtime.rerun_task(project_id, task_id)
    except ProjectInitFailedError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"專案 {project_id} 在資料庫初始化失敗，無法執行任務；請查看伺服器 log 後重新啟動伺服器再試",
        ) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail=f"找不到任務：{task_id}") from None
    except ValueError as exc:
        raise HTTPException(
            status_code=409, detail=f"任務 {task_id} 不是 done 或 failed，不能重跑"
        ) from exc
    return {"task": task.model_dump(mode="json")}


@router.post("/projects/{project_id}/tasks/{task_id}/start", status_code=202)
async def start_task(project_id: str, task_id: str, request: Request) -> dict:
    """DB mode: start a pending task that ``AUTO_START_TASKS=off`` kept in the to-do tray.

    ``409`` unless the task is one of those (already queued, running or finished), or when not in DB mode.
    """

    runtime = get_runtime(request)
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    if runtime.task_store != "db":
        raise HTTPException(status_code=409, detail="手動開始任務需要 TASK_STORE=db")
    try:
        task = await runtime.start_task(project_id, task_id)
    except ProjectInitFailedError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"專案 {project_id} 在資料庫初始化失敗，無法執行任務；請查看伺服器 log 後重新啟動伺服器再試",
        ) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail=f"找不到任務：{task_id}") from None
    except ValueError as exc:
        raise HTTPException(
            status_code=409, detail=f"任務 {task_id} 不是等待開始的待辦（已排入佇列、執行中或已結束）"
        ) from exc
    return {"task": task.model_dump(mode="json")}


@router.delete("/projects/{project_id}/tasks/{task_id}")
async def cancel_task(project_id: str, task_id: str, request: Request) -> dict:
    """DB mode: cancel a task that has not started. ``task`` is ``null`` when it is gone, or the task
    with its earlier result when only a rerun was called off.

    ``409`` once it has started (or finished), or when not in DB mode.
    """

    runtime = get_runtime(request)
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    if runtime.task_store != "db":
        raise HTTPException(status_code=409, detail="取消任務需要 TASK_STORE=db；檔案模式請直接改 tasks.yaml")
    try:
        task = await runtime.cancel_task(project_id, task_id)
    except ProjectInitFailedError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"專案 {project_id} 在資料庫初始化失敗，無法取消任務；請查看伺服器 log 後重新啟動伺服器再試",
        ) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail=f"找不到任務：{task_id}") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="這張任務已經開始或結束了，不能取消") from exc
    return {"task": None if task is None else task.model_dump(mode="json")}


@router.post("/projects/{project_id}/tasks/{task_id}/stop")
async def stop_task(project_id: str, task_id: str, request: Request) -> dict:
    """End the Claude Code session that works on the task; the task fails as stopped and nothing more is
    spent. ``409`` when no session works on it (also while it waits for approval)."""

    runtime = get_runtime(request)
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    try:
        await runtime.stop_task(project_id, task_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="沒有 session 正在做這張任務，不能中止") from exc
    except SpaceError as exc:
        raise HTTPException(status_code=502, detail=f"中止沒有完成，請再試一次：{exc}") from exc
    return {"stopped": task_id}


@router.post("/projects/{project_id}/tasks/{task_id}/approve")
def approve_task(project_id: str, task_id: str, request: Request, payload: ApproveRequest | None = None) -> dict:
    """Approve a task paused at a human approval gate, resuming it (task 17).

    Returns ``409`` when the task is not currently awaiting approval, so a
    double-click or a stale UI does not silently no-op.
    """

    runtime = get_runtime(request)
    orchestrator = runtime.ensure_project(project_id)
    if orchestrator is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")
    if orchestrator.session_gate(task_id) is not None:
        picks = [Pick(n.id, n.text) for n in payload.notes] if payload else []
        _, refused = _decide(runtime.approve_session(project_id, task_id, picks, payload and payload.revision), runtime)
        return refused or {"task_id": task_id, "decision": "approved"}
    if payload and payload.notes:
        raise HTTPException(status_code=422, detail="只有 session 線的任務可以存入筆記")
    if not orchestrator.approve(task_id):
        raise HTTPException(
            status_code=409,
            detail=f"Task {task_id} is not awaiting approval",
        )
    return {"task_id": task_id, "decision": "approved"}


@router.post("/projects/{project_id}/tasks/{task_id}/reject")
def reject_task(
    project_id: str, task_id: str, payload: RejectRequest, request: Request
) -> dict:
    """Reject a task paused at a gate, routing it back through rework (task 17).

    The ``note`` is fed to SWE_agent as context on the rework pass. Returns
    ``409`` when the task is not currently awaiting approval.
    """

    runtime = get_runtime(request)
    orchestrator = runtime.ensure_project(project_id)
    if orchestrator is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")
    if orchestrator.session_gate(task_id) is not None:
        _, refused = _decide(
            runtime.reject_session(project_id, task_id, payload.note, payload.budget_usd), runtime, 422)
        return refused or {"task_id": task_id, "decision": "rejected", "note": payload.note}
    if payload.budget_usd is not None:
        raise HTTPException(status_code=422, detail="只有 session 線的任務可以調整費用上限")
    if not orchestrator.reject(task_id, payload.note):
        raise HTTPException(
            status_code=409,
            detail=f"Task {task_id} is not awaiting approval",
        )
    return {"task_id": task_id, "decision": "rejected", "note": payload.note}


def _decide(work, runtime, refused: int = 500) -> tuple[Any, JSONResponse | None]:
    """Run a decision about a session on the runtime's loop: its result, and the answer when files are in the way."""

    try:
        return runtime.run_on_loop(work, timeout=120), None
    except Conflict as exc:
        return None, JSONResponse(status_code=409, content={"detail": str(exc), "conflicts": exc.paths})
    except Outdated as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ChangesError as exc:
        raise HTTPException(status_code=refused, detail=str(exc)) from exc
    except NoteError as exc:
        raise HTTPException(status_code=409 if isinstance(exc, NoteGone) else 422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/projects/{project_id}/tasks/{task_id}/abandon")
def abandon_task(project_id: str, task_id: str, request: Request) -> dict:
    """Give up what a session did: nothing is written and the task fails. ``409`` when it does not wait."""

    orchestrator = get_runtime(request).ensure_project(project_id)
    if orchestrator is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    line = orchestrator.session_gate(task_id)
    if line is None or not line.abandon(task_id):
        raise HTTPException(status_code=409, detail="這張任務不是等待核准的 session 任務，不能放棄")
    return {"task_id": task_id, "decision": "abandoned"}


@router.get("/projects/{project_id}/tasks/{task_id}/changes")
def get_task_changes(project_id: str, task_id: str, request: Request, path: str | None = None) -> dict:
    """What the task's newest session changed: files with their diffs, what was left out, the test and the
    cost. Long diffs are cut; ``?path=`` gives one file in full."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    found = runtime.run_on_loop(runtime.session_changes(project_id, task_id, path))
    if found is None:
        raise HTTPException(status_code=404, detail="這張任務沒有 session 的修改" if path is None else f"沒有這個檔案的修改：{path}")
    return found


@router.post("/projects/{project_id}/tasks/{task_id}/changes/undo")
def undo_task_changes(project_id: str, task_id: str, request: Request) -> dict:
    """Put the project back as it was before the task's changes were written. ``409`` when they are not in
    the project, or when a file was changed again since. ``notes``: what this task added to the notes stays."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    notes, refused = _decide(runtime.undo_changes(project_id, task_id), runtime)
    return refused or {"task_id": task_id, "state": "undone", "notes": notes}


# The log-file agent names of the built-in stations (a custom agent's logs carry its id).
_BUILTIN_LOG_AGENTS = {"PM_agent": "pm", "SWE_agent": "swe", "QA_agent": "qa"}


def status_history_names(roster: list[dict], runs: list[dict]):
    """``agent name in a log file -> display name``: the roster's current name, else the name in
    the newest run snapshot that has the seat (an agent deleted since), else the name itself."""

    names: dict[str, str] = {}
    for run in reversed(runs):  # oldest first, so newer snapshots overwrite older ones
        for seat in run.get("seats") or []:
            names[seat["id"]] = seat.get("display_name") or seat["id"]
    for view in roster:
        names[view["id"]] = view.get("display_name") or view["id"]

    def display_name(agent: str) -> str:
        return names.get(_BUILTIN_LOG_AGENTS.get(agent, agent), agent)

    return display_name


@router.get("/projects/{project_id}/tasks/{task_id}")
def get_task_detail(project_id: str, task_id: str, request: Request) -> dict:
    """Return full detail for a single task (task 15).

    Combines three sources so the UI can show everything in one panel:

    * the task's stored fields (status, priority, rework_count, timestamps,
      title, description) from ``tasks.yaml`` / ``TODO.md``;
    * its per-station outputs (``pm_output`` / ``swe_output`` / ``qa_output``)
      rebuilt from the deliverable files the pipeline wrote;
    * a status history and log links derived from its agent log files.
    """

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")

    if runtime.task_store == "db":
        task = runtime.run_on_loop(runtime.get_task_db(project_id, task_id))
    else:
        task = next(
            (t for t in runtime.load_tasks(project_id) if t.id == task_id), None
        )
    if task is None:
        raise HTTPException(status_code=404, detail=f"Unknown task: {task_id}")

    project_path = runtime.project_path(project_id)
    runs = runtime.run_on_loop(runtime.task_runs(project_id, task_id))

    detail = task.model_dump(mode="json")
    # Rebuild the per-station outputs from the persisted deliverables; the
    # in-memory Task the pipeline populated is not itself stored.
    detail.update(read_station_outputs(project_path, task_id))

    logs = list_task_logs(project_path, task_id)
    base = f"/api/projects/{project_id}/tasks/{task_id}"
    # ``agent`` is the name in the log file; ``display_name`` is what the UI shows (Task 26a).
    display_name = status_history_names(runtime.roster_views(project_id), runs)
    log_links = [
        {
            "name": entry["name"],
            "agent": entry["agent"],
            "timestamp": entry["timestamp"],
            "status": entry["status"],
            "execution_time": entry["execution_time"],
            "size": entry["size"],
            "content": entry["content"],
            "content_url": f"{base}/logs/{entry['name']}",
            "display_name": display_name(entry["agent"]),
        }
        for entry in logs
    ]
    # A lightweight status history: one entry per agent run, in chronological
    # (log filename) order, plus the task's current status as the latest point.
    status_history = [
        {
            "agent": entry["agent"],
            "status": entry["status"],
            "timestamp": entry["timestamp"],
            "display_name": display_name(entry["agent"]),
        }
        for entry in logs
    ]

    deliverables = [
        {
            "name": path.name,
            "size": path.stat().st_size,
            "download_url": f"{base}/deliverables/{path.name}",
        }
        for path in list_deliverables(project_path, task_id)
    ]

    for run in runs:
        for execution in run.get("executions", []):
            name = Path(execution["report_path"]).name if execution.get("report_path") else None
            execution["report_url"] = f"{base}/deliverables/{name}" if name else None

    return {
        "task": detail,
        "status_history": status_history,
        "logs": log_links,
        "deliverables": deliverables,
        # Accumulated LLM spend for this task (task 16).
        "usage": runtime.usage_tracker.task_usage(project_id, task_id).to_dict(),
        # True while AUTO_START_TASKS=off keeps this pending task waiting for POST .../start.
        "startable": runtime.is_startable(project_id, task_id),
        # Its history runs, newest first ([] in file mode), and each station's latest output in
        # the seat order of the newest run (plan §7.1a).
        "runs": runs,
        "agent_outputs": read_agent_outputs(
            project_path, task_id, runs[0]["seats"] if runs else runtime.current_seats(project_id)
        ),
    }


@router.get("/projects/{project_id}/tasks/{task_id}/logs")
def list_task_logs_endpoint(project_id: str, task_id: str, request: Request) -> dict:
    """List a task's agent log files with metadata and contents (Req 9.1, 9.2)."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")

    base = f"/api/projects/{project_id}/tasks/{task_id}"
    logs = [
        {**entry, "content_url": f"{base}/logs/{entry['name']}"}
        for entry in list_task_logs(runtime.project_path(project_id), task_id)
    ]
    return {"task_id": task_id, "logs": logs}


@router.get("/projects/{project_id}/tasks/{task_id}/logs/{filename}")
def get_task_log(
    project_id: str, task_id: str, filename: str, request: Request
) -> PlainTextResponse:
    """Return the raw contents of a single log file for a task."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")

    path = resolve_task_log(runtime.project_path(project_id), task_id, filename)
    if path is None:
        raise HTTPException(status_code=404, detail=f"Unknown log: {filename}")
    return PlainTextResponse(path.read_text(encoding="utf-8"))


@router.get("/projects/{project_id}/tasks/{task_id}/deliverables")
def list_task_deliverables(project_id: str, task_id: str, request: Request) -> dict:
    """List the deliverable files a task produced, with per-file download URLs."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")

    files = list_deliverables(runtime.project_path(project_id), task_id)
    base = f"/api/projects/{project_id}/tasks/{task_id}/deliverables"
    return {
        "task_id": task_id,
        "deliverables": [
            {
                "name": path.name,
                "size": path.stat().st_size,
                "download_url": f"{base}/{path.name}",
            }
            for path in files
        ],
    }


@router.get("/projects/{project_id}/tasks/{task_id}/deliverables/{filename}")
def download_task_deliverable(
    project_id: str, task_id: str, filename: str, request: Request
) -> FileResponse:
    """Download a single deliverable file for a task."""

    runtime = get_runtime(request)
    if runtime.ensure_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project_id}")

    path = resolve_deliverable(runtime.project_path(project_id), task_id, filename)
    if path is None:
        raise HTTPException(status_code=404, detail=f"Unknown deliverable: {filename}")
    return FileResponse(path, filename=path.name)
