"""A throwaway backend for the execution station's browser test (execution-station Task 24).

``python scripts/serve_fake_exec.py --port 18765`` serves the real app with in-memory repositories,
``RUNNER_MODE=fake`` and the Mock LLM, on an empty project ``demo``. No Docker, no database and no
API key. The first run fails once and is reworked (``FAKE_RUNNER_FAIL_FIRST`` / ``MOCK_RUN_FAIL_FIRST``),
each command waits ``MOCK_STEP_DELAY_MS`` so the progress can be watched. Execution is not switched on
here: the test does that through the HUD. Everything lives in a temp directory removed on exit.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.update({
    "FORCE_MOCK": "true", "MOCK_LLM_DELAY": "0", "RUNNER_MODE": "fake", "PIPELINE_ENGINE": "langgraph",
    "FAKE_RUNNER_FAIL_FIRST": "1", "MOCK_RUN_FAIL_FIRST": "1",
})
os.environ.setdefault("MOCK_STEP_DELAY_MS", "400")
for _name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "RUNNER_IMAGE_ALLOWLIST"):
    os.environ.pop(_name, None)

import uvicorn  # noqa: E402
import yaml  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from core.runtime import FactoryRuntime  # noqa: E402
from core.stores.memory import (  # noqa: E402
    InMemoryLineupRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemoryTaskRepository,
)
from main import create_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--project", default="demo")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / args.project).mkdir()
        (root / args.project / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
        tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
        projects = InMemoryProjectRepository(tasks, runs)
        app = create_app(projects_dir=str(root))
        app.state.runtime = FactoryRuntime(
            projects_dir=root, task_store="db", task_repo=tasks, run_repo=runs, project_repo=projects,
            lineup_repo=InMemoryLineupRepository(projects), checkpointer=InMemorySaver(),
        )
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
