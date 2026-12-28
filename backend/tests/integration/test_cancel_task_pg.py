"""Cancelling a to-do task on PostgreSQL."""

from __future__ import annotations

import pytest

from core.stores.pg import PgProjectRepository, PgRunRepository, PgTaskRepository
from tests.integration.test_stores_pg import sessions  # noqa: F401
from tests.stores.contract_cancel import CancelContract

pytestmark = pytest.mark.integration


class TestPgCancel(CancelContract):
    @pytest.fixture
    def repos(self, sessions):  # noqa: F811
        return PgProjectRepository(sessions), PgTaskRepository(sessions), PgRunRepository(sessions)
