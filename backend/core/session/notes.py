"""The project notes: what every session of the project reads at its start (plan S14, R11).

A lead only proposes. Its file is hostile input: a project can hold text that talks it into anything, and
what is approved is read by all later sessions. So nothing counts before the user accepts it, and the texts
stay one short line each.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from core.session.export import visible
from core.session.secrets import has_secret
from core.stores import NoteRecord, NoteRepository

APPROVED_MAX = 40
PROPOSED_MAX = 40
PER_TASK = 5
TEXT_MAX = 300  # characters
TOTAL_MAX = 8 * 1024  # bytes, of the approved ones together


class NoteError(Exception):
    """The note can not be kept; the message is for the user."""


class NoteGone(NoteError):
    """There is no such note, or a proposal is about one that reads differently now."""


@dataclass(frozen=True)
class Pick:
    """A proposal the user accepts, with their own wording if they changed it."""

    id: int
    text: str | None = None


def clean(text: object) -> str:
    if not isinstance(text, str):
        raise NoteError("筆記必須是文字")
    line = " ".join("".join(c if visible(c) else " " for c in text).split())
    if not line:
        raise NoteError("筆記不能是空的")
    if len(line) > TEXT_MAX:
        raise NoteError(f"每條筆記最多 {TEXT_MAX} 個字")
    if has_secret(line):
        raise NoteError("內容看起來像金鑰或密碼，不能存成筆記")
    return line


def read_proposals(raw: bytes | None, given: Sequence[dict]) -> list[dict]:
    """The usable ones of ``notes.json``. ``given``: the notes the session was started with, the only ones it
    can mean."""

    try:
        found = json.loads(raw or b"[]")
    except (ValueError, RecursionError):
        return []
    known = {n["id"]: n["text"] for n in given}
    usable, touched = [], set()
    for item in found if isinstance(found, list) else []:
        if len(usable) == PER_TASK:
            break
        if not isinstance(item, dict):
            continue
        action, target = item.get("action"), item.get("id")
        try:
            if action == "add":
                usable.append({"action": "add", "text": clean(item.get("text"))})
            elif action in ("change", "delete") and type(target) is int and target in known and target not in touched:
                text = clean(item.get("text")) if action == "change" else known[target]
                usable.append({"action": action, "text": text, "target_id": target, "target_text": known[target]})
                touched.add(target)
        except NoteError:
            continue
    return usable


def _within(notes: Iterable[NoteRecord]) -> None:
    texts = [n.text for n in notes]
    if len(texts) > APPROVED_MAX or sum(len(t.encode()) for t in texts) > TOTAL_MAX:
        raise NoteError(f"筆記已滿（最多 {APPROVED_MAX} 條、共 {TOTAL_MAX // 1024} KB），請先整理舊的筆記")


class NoteBook:
    def __init__(self, repo: NoteRepository) -> None:
        self._repo = repo
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # by project: check, then store

    async def for_session(self, project_id: str) -> list[dict]:
        return [{"id": n.id, "text": n.text} for n in await self._repo.list(project_id, "approved")]

    async def view(self, project_id: str) -> dict:
        notes = await self._repo.list(project_id)
        approved = {n.id: n for n in notes if n.status == "approved"}
        proposed = [n for n in notes if n.status == "proposed"]
        return {
            "notes": [self._shown(n) for n in approved.values()],
            "proposals": [self._shown(n) | {
                "action": n.action, "target_id": n.target_id, "target_text": n.target_text, "stale": self._stale(n, approved),
            } for n in proposed],
            "proposals_full": len(proposed) >= PROPOSED_MAX,
            "limits": {"notes": APPROVED_MAX, "text": TEXT_MAX, "bytes": TOTAL_MAX, "proposals": PROPOSED_MAX},
        }

    @staticmethod
    def _shown(n: NoteRecord) -> dict:
        return {"id": n.id, "text": n.text, "task_id": n.task_id, "created_at": n.created_at, "updated_at": n.updated_at}

    @staticmethod
    def _stale(n: NoteRecord, approved: dict[int, NoteRecord]) -> bool:
        return n.action != "add" and (n.target_id not in approved or approved[n.target_id].text != n.target_text)

    async def of_task(self, project_id: str, task_id: str) -> list[dict]:
        return [self._shown(n) for n in await self._repo.list(project_id, "approved") if n.task_id == task_id]

    async def propose(self, project_id: str, task_id: str, proposals: list[dict]) -> None:
        """In place of what this task proposed before; beyond ``PROPOSED_MAX`` waiting ones nothing is taken."""

        async with self.locks[project_id]:
            notes = await self._repo.list(project_id)
            for n in notes:
                if n.status == "proposed" and n.task_id == task_id:
                    await self._repo.delete(project_id, n.id)
            others = [n for n in notes if n.status == "approved" or n.task_id != task_id]
            room = PROPOSED_MAX - sum(n.status == "proposed" for n in others)
            known = {n.text for n in others if n.action == "add"}
            fresh = [p for p in proposals if p["action"] != "add" or p["text"] not in known]
            for p in fresh[:max(0, room)]:
                await self._repo.add(NoteRecord(project_id, "proposed", task_id=task_id, **p))

    # -- the user -----------------------------------------------------------------------------------
    async def add(self, project_id: str, text: str) -> dict:
        note = NoteRecord(project_id, "approved", clean(text))
        async with self.locks[project_id]:
            _within([*await self._repo.list(project_id, "approved"), note])
            return self._shown(await self._repo.add(note))

    async def edit(self, project_id: str, note_id: int, text: str) -> None:
        """A note or a proposal; a proposal still waits afterwards."""

        text = clean(text)
        async with self.locks[project_id]:
            notes = {n.id: n for n in await self._repo.list(project_id)}
            if note_id not in notes:
                raise NoteGone("這條筆記已經不在了")
            if notes[note_id].action == "delete" and notes[note_id].status == "proposed":
                raise NoteError("刪除的提議沒有文字可以修改")
            notes[note_id] = replace(notes[note_id], text=text)
            _within(n for n in notes.values() if n.status == "approved")
            await self._repo.update(project_id, note_id, text=text)

    async def remove(self, project_id: str, note_id: int) -> None:
        """Delete a note, or turn a proposal down."""

        if not await self._repo.delete(project_id, note_id):
            raise NoteGone("這條筆記已經不在了")

    async def accept(self, project_id: str, picks: Sequence[Pick]) -> None:
        async with self.locks[project_id]:
            await self.store(project_id, await self.check(project_id, picks))

    async def check(self, project_id: str, picks: Sequence[Pick]) -> list[NoteRecord]:
        """The picked proposals with their final texts, if all of them can be taken together. The caller
        holds the lock until it has called :meth:`store`."""

        notes = {n.id: n for n in await self._repo.list(project_id)}
        after = {id: n for id, n in notes.items() if n.status == "approved"}
        picked: dict[int, NoteRecord] = {}
        for pick in picks:
            n = notes.get(pick.id)
            if n is None or n.status != "proposed" or pick.id in picked:
                raise NoteGone("這個提議已經處理過了，請重新整理")
            if self._stale(n, after):
                raise NoteGone("提議要改的那條筆記已經變更，請直接編輯筆記或刪除這個提議")
            n = n if n.action == "delete" or pick.text is None else replace(n, text=clean(pick.text))
            picked[n.id] = n
            if n.action == "add":
                after[n.id] = n
            elif n.action == "change":
                after[n.target_id] = replace(after[n.target_id], text=n.text)
            else:
                del after[n.target_id]
        if picked:
            _within(after.values())
        return list(picked.values())

    async def store(self, project_id: str, picked: Iterable[NoteRecord]) -> None:
        """All of them or, after an error, none."""

        changed, gone = {}, []
        for n in picked:
            if n.action == "add":
                changed[n.id] = {"status": "approved", "text": n.text}
                continue
            gone.append(n.id)
            if n.action == "change":
                changed[n.target_id] = {"text": n.text}
            else:
                gone.append(n.target_id)
        await self._repo.rewrite(project_id, changed, gone)
