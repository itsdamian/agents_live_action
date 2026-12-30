"""Contract of SessionRepository and NoteRepository (specs/claude-session-lines, Task 10)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from core.stores import NoteRecord, SessionAgentRecord, SessionRecord

T = datetime(2026, 12, 30, 10, 0, 0)


def session(id="s1", task_id="t1", status="working", minutes=0, **more):
    return SessionRecord(**{"id": id, "project_id": "p", "task_id": task_id, "pipeline_id": "main", "status": status,
                            "budget_usd": 2.0, "created_at": T + timedelta(minutes=minutes), **more})


def plain(record):
    return replace(record, updated_at=None)


class SessionRepositoryContract:
    """Subclass (prefixed ``Test``); ``sessions`` is a fixture returning the repository."""

    def test_a_session_is_stored_updated_and_found(self, sessions):
        async def scenario():
            await sessions.create(session(settings={"max_total": 3}, notes=[{"id": 1, "text": "x"}]))
            await sessions.create(session("s2", minutes=5))
            await sessions.create(session("s3", "t2", status="done", minutes=6))
            assert plain(await sessions.get("s1")) == session(settings={"max_total": 3}, notes=[{"id": 1, "text": "x"}])
            assert (await sessions.latest("p", "t1")).id == "s2" and await sessions.latest("p", "none") is None
            assert [s.id for s in await sessions.list_open("p")] == ["s1", "s2"] and await sessions.list_open("q") == []
            changes = {"files": [{"path": "a", "kind": "added"}]}
            assert await sessions.update("s1", status="stopped", cost_usd=0.123456, tests_passed=False, changes=changes, output_offset=2**40)
            stored = await sessions.get("s1")
            assert (stored.status, stored.cost_usd, stored.tests_passed, stored.changes, stored.output_offset) == (
                "stopped", 0.123456, False, changes, 2**40)
            assert await sessions.update("s1", changes=None) and (await sessions.get("s1")).changes is None
            assert [s.id for s in await sessions.list_open("p")] == ["s2"]
            assert await sessions.update("none", status="done") is False

        asyncio.run(scenario())

    @pytest.mark.parametrize("field", ["id", "task_id", "created_at", "unknown"])
    def test_what_is_fixed_or_unknown_can_not_be_updated(self, sessions, field):
        with pytest.raises(ValueError):
            asyncio.run(sessions.update("s1", **{field: "x"}))

    def test_agents_are_replaced_and_listed_as_they_started(self, sessions):
        async def scenario():
            await sessions.create(session())
            lead = SessionAgentRecord("s1", "lead", "Lead", "working", T)
            second = SessionAgentRecord("s1", "b", "Two", "working", T + timedelta(seconds=2), role="general-purpose")
            for a in (second, SessionAgentRecord("s1", "c", "One", "working", T + timedelta(seconds=1)), lead):
                await sessions.save_agent(a)
            done = replace(second, status="done", summary="fine", cost_usd=0.5, input_tokens=9, ended_at=T + timedelta(seconds=9))
            await sessions.save_agent(done)
            agents = await sessions.list_agents("s1")
            assert [a.id for a in agents] == ["lead", "c", "b"] and agents[2] == done
            assert await sessions.list_agents("none") == []

        asyncio.run(scenario())


class NoteRepositoryContract:
    """``notes`` is a fixture returning the repository."""

    def test_notes_are_kept_per_project(self, notes):
        async def scenario():
            a = await notes.add(NoteRecord("p", "approved", "金額一律用整數分", task_id="t1"))
            b = await notes.add(NoteRecord("p", "proposed", "new text", action="change", target_id=a.id, target_text=a.text))
            other = await notes.add(NoteRecord("q", "approved", "other"))
            assert len({a.id, b.id, other.id}) == 3 and a.created_at is not None
            assert await notes.list("p") == [a, b] and await notes.list("p", "approved") == [a]
            assert await notes.get("p", b.id) == b and await notes.get("p", other.id) is None
            assert await notes.update("p", a.id, text="changed") and (await notes.get("p", a.id)).text == "changed"
            assert not await notes.update("p", other.id, text="x") and not await notes.delete("p", other.id)
            assert await notes.delete("p", a.id) and await notes.list("p") == [b] and await notes.list("q") == [other]
            with pytest.raises(ValueError):
                await notes.update("p", b.id, task_id="q")
            c = await notes.add(NoteRecord("p", "proposed", "c"))
            await notes.rewrite("p", {b.id: {"text": "b2", "status": "approved"}, other.id: {"text": "x"}}, [c.id, other.id])
            assert [(n.text, n.status) for n in await notes.list("p")] == [("b2", "approved")] and await notes.list("q") == [other]
            with pytest.raises(ValueError):
                await notes.rewrite("p", {b.id: {"task_id": "q"}}, [b.id])
            assert await notes.get("p", b.id)

        asyncio.run(scenario())
