"""Record the execution station's fake-runner run as a HUD replay (execution-station Task 24).

Usage::

    python scripts/record_exec_replay.py --out ../frontend/public/replay/recorded-exec.jsonl [--min-gap-ms 450]

No Docker, no API key and no database: it starts the real app in this process with in-memory
repositories, ``RUNNER_MODE=fake`` (``FakeRunner``), ``FORCE_MOCK=true``, switches the Go template
on, seats a run agent behind SWE, and sends one task. The first manifest the Mock SWE writes is
broken (``MOCK_RUN_FAIL_FIRST``) and the fake runner fails it (``FAKE_RUNNER_FAIL_FIRST``), so the
recording shows one rework: runner fails -> SWE reworks -> runner passes -> QA -> done.

``MOCK_STEP_DELAY_MS`` paces the fake runner per command, so the progress events reach the socket
while the runner is still working (without it the whole run ends inside one 50 ms poll and the
progress would arrive after ``done``). Frames are stored in arrival order (the ``agent:phase`` live channel and the ordinary events are
separate channels, so their interleaving is not fixed; the recording keeps what really arrived).
``t`` is stretched like ``record_ws.py --replay-out`` does so the steps are visible when played back.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ENV = {
    "FORCE_MOCK": "true", "MOCK_LLM_DELAY": "0", "RUNNER_MODE": "fake",
    "FAKE_RUNNER_FAIL_FIRST": "1", "MOCK_STEP_DELAY_MS": "250", "MOCK_RUN_FAIL_FIRST": "1", "PIPELINE_ENGINE": "langgraph",
}
for _name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "RUNNER_IMAGE_ALLOWLIST"):
    os.environ.pop(_name, None)
os.environ.update(ENV)

import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from core.execution import templates  # noqa: E402
from core.runtime import FactoryRuntime  # noqa: E402
from core.stores.memory import (  # noqa: E402
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app  # noqa: E402
from record_ws import to_replay  # noqa: E402

PROJECT = "demo"
RUN_AGENT = {"display_name": "執行", "duty": "在沙盒執行建置與測試", "kind": "run", "look": "visor",
             "id": "runner", "after": "swe"}


def record(title: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / PROJECT).mkdir()
        (root / PROJECT / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
        tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
        projects = InMemoryProjectRepository(tasks, runs)
        app = create_app(projects_dir=str(root))
        app.state.runtime = FactoryRuntime(
            projects_dir=root, task_store="db", task_repo=tasks, run_repo=runs, project_repo=projects,
            lineup_repo=InMemoryLineupRepository(projects), checkpointer=InMemorySaver(),
        )
        base = f"/api/projects/{PROJECT}"
        lines: list[dict] = []
        with TestClient(app) as client:
            go = {**templates.get_template("go").model_dump(), "enabled": True}
            assert client.put(f"{base}/execution", json=go).status_code == 200
            assert client.post(f"{base}/agents", json=RUN_AGENT).status_code == 201
            with client.websocket_connect(f"/ws/{PROJECT}") as ws:
                started = time.monotonic()
                first = ws.receive_json()
                assert first["event"] == "snapshot"
                lines.append({"t": 0, "event": "snapshot", "data": first["data"]})
                assert client.post(f"{base}/tasks", json={"title": title}).status_code == 201
                while True:
                    message = ws.receive_json()
                    lines.append({"t": int((time.monotonic() - started) * 1000), "event": message["event"],
                                  "data": message["data"]})
                    if message["event"] in ("task:completed", "task:failed"):
                        break
    return lines


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--title", default="加上問候函式")
    parser.add_argument("--min-gap-ms", type=int, default=450)
    args = parser.parse_args()
    lines = to_replay(record(args.title), args.min_gap_ms)
    Path(args.out).write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    print(f"{len(lines)} lines -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
