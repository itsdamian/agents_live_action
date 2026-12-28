"""The snapshot's ``live`` entries with two lines working the same agents at once (QA gate H, F4).

A seat on the default line is keyed by its id, a seat on another line "<line>/<seat>" (as the HUD keys
its desks), so after a reconnect each floor's desks get their own task's last phase back instead of
one line's overwriting the other's.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from tests.test_api_pipelines import FAST as FAST_BODY
from tests.test_api_pipelines import _world
from tests.test_execution_api import PROJECT, _env, _url, wait_status  # noqa: F401  (the env fixture comes with the module)

pytestmark = pytest.mark.skipif(
    config.get_pipeline_engine() != "langgraph", reason="several lines need the graph engine"
)


def test_two_lines_at_their_gates_keep_their_own_live_entries(tmp_path):
    _, app = _world(tmp_path)
    with TestClient(app) as client:
        assert client.post(_url("/pipelines"), json=FAST_BODY).status_code == 201  # fast: pm, swe
        on_main = client.post(_url("/tasks"), json={"title": "main", "approval": "after_swe"}).json()["task"]["id"]
        on_fast = client.post(_url("/tasks"), json={"title": "fast", "approval": "after_swe", "pipeline": "fast"}).json()["task"]["id"]
        wait_status(client, on_main, "awaiting_approval")
        wait_status(client, on_fast, "awaiting_approval")

        live = app.state.runtime.snapshot(PROJECT)["live"]
        assert {k: v["task_id"] for k, v in live.items()} == {
            "pm": on_main, "swe": on_main, "fast/pm": on_fast, "fast/swe": on_fast,
        }

        # A seat leaving the other line takes only that line's entry with it.
        assert client.post(_url(f"/tasks/{on_fast}/approve")).status_code == 200
        wait_status(client, on_fast, "done")
        assert client.put(_url("/pipelines/fast"), json={"seats": ["pm"]}).status_code == 200
        live = app.state.runtime.snapshot(PROJECT)["live"]
        assert "fast/swe" not in live and live["swe"]["task_id"] == on_main
