"""Task 39 on a real PostgreSQL: the repository contract, and a proposal decided after a restart."""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient

from core.stores.pg import PgProposalRepository
from db.session import create_engine_for, session_factory
from main import create_app
from tests.integration.conftest import alembic_config, to_sqlalchemy_url
from tests.integration.test_gate_restart import pg_env  # noqa: F401
from tests.stores.contract_proposals import ProposalRepositoryContract, record
from tests.test_staffing_api import URL, begin, ids, roster, seats

pytestmark = pytest.mark.integration


class TestPgProposals(ProposalRepositoryContract):
    @pytest.fixture
    def proposals(self, migrated_db_sqlalchemy_url):
        engine = create_engine_for(migrated_db_sqlalchemy_url, null_pool=True)
        yield PgProposalRepository(session_factory(engine))
        asyncio.run(engine.dispose())

    def test_many_at_once_give_one(self, proposals):
        async def scenario():
            return await asyncio.gather(*(proposals.create(record()) for _ in range(8)))

        assert sorted(asyncio.run(scenario())) == [False] * 7 + [True]


def test_downgrade_0005_drops_only_the_proposals(empty_db_url):
    cfg = alembic_config(to_sqlalchemy_url(empty_db_url))
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0004")
    with psycopg.connect(empty_db_url) as conn:
        assert conn.execute("SELECT to_regclass('staffing_proposals'), to_regclass('imports')").fetchone() == (None, "imports")
    command.upgrade(cfg, "head")


def test_a_proposal_is_decided_after_a_restart(tmp_path, pg_env, migrated_db_url):  # noqa: F811
    source = tmp_path / "shop" / "source"
    source.mkdir(parents=True)
    (source / "App.tsx").write_text("x", encoding="utf-8")
    (source / "Dockerfile").write_text("FROM x", encoding="utf-8")
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        pid, body = begin(client)
        assert ids(body) == ["pm", "designer", "swe", "security", "qa"]
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        assert client.get(f"{URL}/{pid}").json() == body
        assert client.post(f"{URL}/{pid}/decision", json={"action": "accept", "proposal": {"seats": []}}).status_code == 422
        assert client.post(f"{URL}/{pid}/decision", json={"action": "accept"}).json()["status"] == "applied"
        assert seats(client) == ids(body) and roster(client) == ["pm", "swe", "qa", "designer", "security"]
    with TestClient(create_app(projects_dir=str(tmp_path))) as client:
        assert seats(client) == ids(body)
    with psycopg.connect(migrated_db_url) as conn:
        assert conn.execute("SELECT count(*) FROM checkpoints WHERE thread_id LIKE 'staffing:%'").fetchone() == (0,)
