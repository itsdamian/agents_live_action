"""The project notes of the session lines (specs/claude-session-lines, plan S14)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from api.projects import get_runtime
from core.session.notes import NoteBook, NoteError, NoteGone, Pick

router = APIRouter(prefix="/api", tags=["notes"])


class NewNote(BaseModel):
    text: str


class NoteChange(BaseModel):
    text: str | None = None
    accept: bool = False  # a proposal takes effect, with ``text`` if given


async def _book(request: Request, project_id: str) -> NoteBook:
    runtime = get_runtime(request)
    if await asyncio.to_thread(runtime.ensure_project, project_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到專案：{project_id}")
    if runtime.notes is None:
        raise HTTPException(status_code=409, detail="專案筆記需要 TASK_STORE=db")
    return runtime.notes


def _refused(exc: NoteError) -> HTTPException:
    return HTTPException(status_code=409 if isinstance(exc, NoteGone) else 422, detail=str(exc))


@router.get("/projects/{project_id}/notes")
async def get_notes(project_id: str, request: Request) -> dict:
    """The notes every session reads, and the proposals that wait for the user."""

    return await (await _book(request, project_id)).view(project_id)


@router.post("/projects/{project_id}/notes", status_code=201)
async def add_note(project_id: str, payload: NewNote, request: Request) -> dict:
    try:
        return await (await _book(request, project_id)).add(project_id, payload.text)
    except NoteError as exc:
        raise _refused(exc) from exc


@router.put("/projects/{project_id}/notes/{note_id}")
async def change_note(project_id: str, note_id: int, payload: NoteChange, request: Request) -> dict:
    """Change the text of a note or a proposal, or accept a proposal."""

    book = await _book(request, project_id)
    try:
        if payload.accept:
            await book.accept(project_id, [Pick(note_id, payload.text)])
        elif payload.text is not None:
            await book.edit(project_id, note_id, payload.text)
        return await book.view(project_id)
    except NoteError as exc:
        raise _refused(exc) from exc


@router.delete("/projects/{project_id}/notes/{note_id}")
async def delete_note(project_id: str, note_id: int, request: Request) -> dict:
    """Delete a note, or turn a proposal down."""

    book = await _book(request, project_id)
    try:
        await book.remove(project_id, note_id)
    except NoteError as exc:
        raise _refused(exc) from exc
    return await book.view(project_id)
