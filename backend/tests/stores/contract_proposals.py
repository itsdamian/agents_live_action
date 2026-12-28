"""Contract every ProposalRepository must satisfy (Task 39)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import pytest

from core.stores import ProposalRecord

T = datetime(2026, 12, 28, 10, 0, 0)


def record(status="running", project_id="p", **over):
    return ProposalRecord(**{"id": str(uuid.uuid4()), "project_id": project_id, "status": status, "created_at": T, **over})


class ProposalRepositoryContract:
    """Subclass (prefixed ``Test``); ``proposals`` is a fixture returning the repository."""

    def test_a_proposal_is_stored_and_updated(self, proposals):
        async def scenario():
            new = record()
            assert await proposals.create(new) is True
            assert await proposals.get(new.id) == new == await proposals.get_open("p")
            data, errors = {"summary": "s", "seats": []}, [{"field": "x", "message": "y"}]
            assert await proposals.update(new.id, status="applied", proposal=data, errors=errors, fallback=True, decided_at=T)
            assert await proposals.get(new.id) == record(
                "applied", id=new.id, proposal=data, errors=errors, fallback=True, decided_at=T)
            assert await proposals.get_open("p") is None
            other = str(uuid.uuid4())
            assert await proposals.get(other) is None
            assert await proposals.update(other, status="failed", proposal=None, errors=[], fallback=False) is False

        asyncio.run(scenario())

    @pytest.mark.parametrize("status", ["running", "awaiting_review"])
    def test_one_unfinished_proposal_per_project(self, proposals, status):
        async def scenario():
            assert await proposals.create(record("rejected")) and await proposals.create(record(status))
            assert await proposals.create(record()) is False
            assert await proposals.create(record(project_id="q")) is True

        asyncio.run(scenario())

    def test_an_unknown_status_is_refused(self, proposals):
        with pytest.raises(Exception):  # ValueError here, a CHECK violation in the database
            asyncio.run(proposals.create(record("odd")))
