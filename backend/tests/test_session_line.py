"""Session lines: the settings, and what the stores keep of them (Task 10)."""

from __future__ import annotations

import asyncio

import pytest

from core.stores import PipelineRecord
from core.stores.memory import InMemoryLineupRepository, InMemoryNoteRepository, InMemorySessionRepository
from models.session_line import DEFAULTS, session_settings, validate_mode, validate_session
from tests.stores.contract_sessions import NoteRepositoryContract, SessionRepositoryContract


class TestMemorySessions(SessionRepositoryContract):
    @pytest.fixture
    def sessions(self):
        return InMemorySessionRepository()


class TestMemoryNotes(NoteRepositoryContract):
    @pytest.fixture
    def notes(self):
        return InMemoryNoteRepository()


def test_the_defaults_are_valid_and_filled_in():
    assert validate_session(DEFAULTS) == [] and validate_session(None) == [] and validate_session({}) == []
    assert session_settings(None) == DEFAULTS
    assert session_settings({"max_total": 0})["max_total"] == 0 and session_settings({"max_total": 0})["budget_usd"] == 2.0


@pytest.mark.parametrize("value, field", [
    ("x", "session"), ({"lead_name": " "}, "session.lead_name"), ({"lead_name": "x" * 15}, "session.lead_name"), ({"lead_name": "a\nb"}, "session.lead_name"), ({"key": 1}, "session"), ({"model": "gpt-4o"}, "session.model"), ({"delegation": "always"}, "session.delegation"),
    ({"instructions": None}, "session.instructions"), ({"instructions": "x" * 4001}, "session.instructions"),
    ({"max_concurrent": 0}, "session.max_concurrent"), ({"max_concurrent": 9}, "session.max_concurrent"),
    ({"max_concurrent": True}, "session.max_concurrent"), ({"max_total": 1.5}, "session.max_total"), ({"max_total": -1}, "session.max_total"),
    ({"budget_usd": 0.05}, "session.budget_usd"), ({"budget_usd": 21}, "session.budget_usd"), ({"budget_usd": float("nan")}, "session.budget_usd"),
    ({"budget_usd": "2"}, "session.budget_usd"), ({"timeout_min": 4}, "session.timeout_min"), ({"timeout_min": None}, "session.timeout_min"),
])
def test_what_is_out_of_range_is_refused(value, field):
    assert [e["field"] for e in validate_session(value)] == [field]


def test_the_mode():
    assert validate_mode("seats") == validate_mode("session") == []
    assert validate_mode("both") and validate_mode(None)


def test_a_line_keeps_its_mode_and_settings():
    async def scenario():
        repo = InMemoryLineupRepository()
        settings = {"max_total": 3}
        await repo.save_pipeline("p", PipelineRecord("ai", "AI", False, ("lead",), mode="session", session=settings))
        settings["max_total"] = 99
        (await repo.get_pipeline("p", "ai")).session["max_total"] = 50  # copies, as from a database
        stored = await repo.get_pipeline("p", "ai")
        assert (stored.mode, stored.session) == ("session", {"max_total": 3})

    asyncio.run(scenario())
