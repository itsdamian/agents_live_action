"""Session lines on a real PostgreSQL: the repositories and migration 0006 (Task 10)."""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from alembic import command

from core.stores import PipelineRecord
from core.stores.pg import PgLineupRepository, PgNoteRepository, PgSessionRepository
from db.session import create_engine_for, session_factory
from tests.integration.conftest import alembic_config, to_sqlalchemy_url
from tests.stores.contract_sessions import NoteRepositoryContract, SessionRepositoryContract

pytestmark = pytest.mark.integration

LINE = "INSERT INTO pipelines (project_id, id, name, is_default, seats, updated_at) VALUES ('p', 'main', 'x', true, '{pm,swe,qa}', now())"


@pytest.fixture
def factory(migrated_db_sqlalchemy_url):
    engine = create_engine_for(migrated_db_sqlalchemy_url, null_pool=True)
    yield session_factory(engine)
    asyncio.run(engine.dispose())


class TestPgSessions(SessionRepositoryContract):
    @pytest.fixture
    def sessions(self, factory):
        return PgSessionRepository(factory)


class TestPgNotes(NoteRepositoryContract):
    @pytest.fixture
    def notes(self, factory):
        return PgNoteRepository(factory)


def test_a_line_keeps_its_mode_and_settings(factory, migrated_db_url):
    async def scenario():
        repo = PgLineupRepository(factory)
        await repo.save_pipeline("p", PipelineRecord("ai", "AI", False, ("lead",), mode="session", session={"max_total": 3}))
        stored = await repo.get_pipeline("p", "ai")
        assert (stored.mode, stored.session) == ("session", {"max_total": 3})
        await repo.save_pipeline("p", PipelineRecord("ai", "AI", False, ("pm", "swe")))
        stored = await repo.get_pipeline("p", "ai")
        assert (stored.mode, stored.session) == ("seats", None)

    asyncio.run(scenario())
    with psycopg.connect(migrated_db_url) as conn:
        assert conn.execute("SELECT count(*) FROM pipelines WHERE session IS NULL").fetchone() == (1,)


def test_lines_from_before_stay_seats_and_the_way_back_works(empty_db_url):
    cfg = alembic_config(to_sqlalchemy_url(empty_db_url))
    command.upgrade(cfg, "0005")
    with psycopg.connect(empty_db_url) as conn:
        conn.execute(LINE)
    command.upgrade(cfg, "0006")
    with psycopg.connect(empty_db_url) as conn:
        assert conn.execute("SELECT mode, session, seats FROM pipelines").fetchall() == [("seats", None, ["pm", "swe", "qa"])]
        conn.execute("UPDATE pipelines SET mode = 'session'")
    with pytest.raises(RuntimeError, match="session mode"):
        command.downgrade(cfg, "0005")
    with psycopg.connect(empty_db_url) as conn:
        conn.execute("UPDATE pipelines SET mode = 'seats'")
    command.downgrade(cfg, "0005")
    with psycopg.connect(empty_db_url) as conn:
        assert conn.execute("SELECT seats FROM pipelines").fetchall() == [(["pm", "swe", "qa"],)]
        assert conn.execute("SELECT to_regclass('session_runs'), to_regclass('project_notes')").fetchone() == (None, None)
    command.upgrade(cfg, "head")


def test_a_session_goes_with_its_run(migrated_db_url):
    with psycopg.connect(migrated_db_url, autocommit=True) as conn:
        run = conn.execute("INSERT INTO task_runs (project_id, task_id, run_no, started_at) VALUES ('p','t',1,now()) RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO session_runs (id, project_id, task_id, run_id, pipeline_id, status, budget_usd, created_at, updated_at) "
                     "VALUES ('s', 'p', 't', %s, 'main', 'working', 2, now(), now())", (run,))
        conn.execute("INSERT INTO session_agents (session_id, id, name, status, started_at) VALUES ('s', 'lead', 'Lead', 'working', now())")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE session_runs SET status = 'bogus'")
        conn.execute("DELETE FROM task_runs")
        assert conn.execute("SELECT (SELECT count(*) FROM session_runs), (SELECT count(*) FROM session_agents)").fetchone() == (0, 0)
