"""Contract of cancelling a to-do task (plan section 17, O2), for the memory and PostgreSQL stores."""

from __future__ import annotations

import asyncio

from models.task import Status
from tests.stores.contract_tasks import make


class CancelContract:
    """``repos`` is a fixture returning ``(projects, tasks, runs)``."""

    def test_only_a_pending_task_is_removed(self, repos):
        _, tasks, _ = repos

        async def scenario():
            for tid, status in (("task-001", Status.PENDING), ("task-002", Status.IN_PROGRESS), ("task-003", Status.PENDING)):
                await tasks.insert_if_absent("p", make(tid, status=status), source="api")
            assert await tasks.cancel_pending("p", "task-001") is True
            assert await tasks.cancel_pending("p", "task-001") is False
            assert await tasks.cancel_pending("p", "task-002") is False
            assert await tasks.cancel_pending("other", "task-003") is False
            assert await tasks.cancel_pending("p", "task-002", back_to=Status.DONE) is False
            assert {t.id: t.status for t in await tasks.list_tasks("p")} == {
                "task-002": Status.IN_PROGRESS, "task-003": Status.PENDING}
            assert await tasks.cancel_pending("p", "task-003", back_to=Status.FAILED, rework_count=2) is True
            task = await tasks.get("p", "task-003")
            assert (task.status, task.rework_count) == (Status.FAILED, 2)

        asyncio.run(scenario())

    def test_cancelled_entries_are_remembered_beside_the_other_settings(self, repos):
        projects, _, _ = repos

        async def scenario():
            assert await projects.add_cancelled("p", "a", "h1") is False  # no project row
            await projects.create_from_migration("p", settings={"llm": "mock"}, tasks=[])
            for tid, digest in (("a", "h1"), ("b", "h2"), ("a", "h3")):
                assert await projects.add_cancelled("p", tid, digest) is True
            assert await projects.get_settings("p") == {"llm": "mock", "cancelled_tasks": {"a": "h3", "b": "h2"}}

        asyncio.run(scenario())
