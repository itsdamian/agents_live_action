"""Task 36 on a real PostgreSQL: the repository contract, migration 0004, and one import end to end."""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient

from core.stores.pg import PgImportRepository
from db.session import create_engine_for, session_factory
from main import create_app
from tests.integration.conftest import alembic_config, to_sqlalchemy_url
from tests.integration.test_gate_restart import pg_env  # noqa: F401
from tests.stores.contract_imports import ImportRepositoryContract
from tests.test_import_api import finish, local

pytestmark = pytest.mark.integration


class TestPgImports(ImportRepositoryContract):
    @pytest.fixture
    def imports(self, migrated_db_sqlalchemy_url):
        engine = create_engine_for(migrated_db_sqlalchemy_url, null_pool=True)
        yield PgImportRepository(session_factory(engine))
        asyncio.run(engine.dispose())


def test_downgrade_0004_drops_only_imports(empty_db_url):
    cfg = alembic_config(to_sqlalchemy_url(empty_db_url))
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0003")
    with psycopg.connect(empty_db_url) as conn:
        assert conn.execute("SELECT to_regclass('imports'), to_regclass('projects')").fetchone() == (None, "projects")
    command.upgrade(cfg, "head")


def test_an_import_survives_a_restart(tmp_path, monkeypatch, pg_env):  # noqa: F811
    source = tmp_path / "src" / "demo"
    source.mkdir(parents=True)
    (source / "TODO.md").write_text("- [ ] evil\n", encoding="utf-8")
    monkeypatch.setenv("IMPORT_ROOT", str(tmp_path / "src"))
    projects = tmp_path / "projects"
    with TestClient(create_app(projects_dir=str(projects))) as client:
        response = client.post("/api/imports", json=local())
        assert finish(client, response)["status"] == "done"
    with TestClient(create_app(projects_dir=str(projects))) as client:
        assert client.get(f"/api/imports/{response.json()['import_id']}").json()["stats"]["files"] == 1
        assert client.get("/api/projects/shop").json()["task_count"] == 0
        assert client.post("/api/imports", json=local()).status_code == 409
        runtime = client.app.state.runtime

        async def stored():
            from sqlalchemy import text
            async with runtime._db_engine.connect() as conn:
                return (await conn.execute(text("SELECT source FROM projects WHERE id = 'shop'"))).scalar()

        assert runtime.run_on_loop(stored()) == {"type": "local", "path": "demo"}
