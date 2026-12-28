"""Contract every ImportRepository must satisfy (Task 36)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import pytest

from core.stores import ImportRecord

T = datetime(2026, 12, 28, 10, 0, 0)
SOURCE = {"type": "github", "url": "https://github.com/o/r", "ref": None}


def record(status="queued", **over):
    return ImportRecord(**{"id": str(uuid.uuid4()), "project_id": "p", "source": SOURCE, "status": status,
                           "created_at": T, **over})


class ImportRepositoryContract:
    """Subclass (prefixed ``Test``); ``imports`` is a fixture returning the repository."""

    def test_an_import_is_stored_and_updated(self, imports):
        async def scenario():
            new = record()
            await imports.create(new)
            assert await imports.get(new.id) == new
            stats = {"files": 2, "bytes": 3, "skipped": {}}
            assert await imports.update(new.id, status="done", stats=stats, finished_at=T) is True
            assert await imports.get(new.id) == record("done", id=new.id, stats=stats, finished_at=T)
            other = str(uuid.uuid4())
            assert await imports.get(other) is None and await imports.update(other, status="done") is False

        asyncio.run(scenario())

    def test_an_unknown_status_is_refused(self, imports):
        with pytest.raises(Exception):  # ValueError here, a CHECK violation in the database
            asyncio.run(imports.create(record("odd")))

    def test_only_unfinished_imports_are_failed(self, imports):
        async def scenario():
            rows = [record("queued"), record("copying"), record("done"), record("failed", error="old")]
            for row in rows:
                await imports.create(row)
            assert await imports.fail_unfinished("restart", T) == 2
            after = [await imports.get(r.id) for r in rows]
            assert [(r.status, r.error) for r in after] == [
                ("failed", "restart"), ("failed", "restart"), ("done", None), ("failed", "old")]
            assert await imports.fail_unfinished("restart", T) == 0

        asyncio.run(scenario())
