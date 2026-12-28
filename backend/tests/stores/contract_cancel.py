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

    def test_a_removed_id_is_remembered_and_never_given_again(self, repos):
        projects, tasks, _ = repos

        async def scenario():
            await projects.create_from_migration("p", settings={"llm": "mock"}, tasks=[])
            for digest in ("h1", "h2"):  # two sources may use one id
                await tasks.insert_if_absent("p", make("task-007"), source="yaml", source_hash=digest)
                assert await tasks.is_cancelled("p", "task-007", digest) is False
                assert await tasks.cancel_pending("p", "task-007") is True
            assert [await tasks.is_cancelled("p", "task-007", d) for d in ("h1", "h2", "h3")] == [True, True, False]
            assert await tasks.is_cancelled("other", "task-007", "h1") is False
            assert (await tasks.create("p", "next")).id == "task-008"
            assert await tasks.cancel_pending("p", "task-008") is True  # made in the UI: no hash
            assert (await tasks.create("p", "next")).id == "task-009"
            assert (await projects.get_settings("p"))["llm"] == "mock"

        asyncio.run(scenario())
