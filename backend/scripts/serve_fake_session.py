"""A throwaway backend for the browser tests (``npm run e2e:exec``) and the recorded demo of the session lines (specs/claude-session-lines, Task 26).

``python scripts/serve_fake_session.py --port 18766`` serves the real app with in-memory repositories and Mock
sessions on a project ``demo`` that has a few files. No Docker, no database, no API key, nothing is spent.
``--pace``: seconds between two events of a session. ``[9人]`` in a title: that many subagents;
``[many]``: changes of every kind. Everything lives in a temp directory removed on exit, or in ``--dir``.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.update({
    "FORCE_MOCK": "true", "MOCK_LLM_DELAY": "0", "RUNNER_MODE": "fake", "PIPELINE_ENGINE": "langgraph",
})
os.environ.setdefault("MOCK_STEP_DELAY_MS", "100")
for _name in ("TASK_STORE", "PIPELINE_CHECKPOINTER", "DATABASE_URL", "ANTHROPIC_API_KEY", "RUNNER_IMAGE_ALLOWLIST"):
    os.environ.pop(_name, None)

import uvicorn  # noqa: E402
import yaml  # noqa: E402

from core.runtime import FactoryRuntime  # noqa: E402
from core.session import fake, service  # noqa: E402
from core.session.export import Export  # noqa: E402
from core.stores.memory import (  # noqa: E402
    InMemoryLineupRepository,
    InMemoryNoteRepository,
    InMemoryProjectRepository,
    InMemoryRunRepository,
    InMemorySessionRepository,
    InMemoryTaskRepository,
)
from main import create_app  # noqa: E402


class Crowd(fake.FakeSession):
    def __init__(self, task, record, *, pace: float) -> None:
        super().__init__(task, record, pace=pace)
        self._many = "[many]" in task.title
        self._people = int(found[1]) if (found := re.search(r"\[(\d+)人\]", task.title)) else 0

    async def result(self, base: dict[str, bytes]) -> Export:
        found = await super().result(base)
        if self._many:
            page = "<h1>hello</h1>\n<script>document.title = 'ran'</script>\n<img src=x onerror=\"document.title='ran'\">\n"
            found.files.update({
                "README.md": b"# demo\n\nNow with a search page.\n", "src/page.html": page.encode(), "src/logo.png": bytes(range(256)),
                "src/long.py": "".join(f"value_{i} = {i}\n" for i in range(3000)).encode(),
            })
            found.skip(".env", "受保護的檔案")
            found.files.pop("old.txt", None)
        return found

    def _events(self, n: int) -> list[dict]:
        three = fake._PARTS
        try:
            if self._people:
                fake._PARTS = tuple((f"第 {i} 部分", f"src/part_{i}.py") for i in range(1, self._people + 1))
            return super()._events(n)
        finally:
            fake._PARTS = three


def make_app(tmp: Path, project: str, pace: float):
    service.FakeSession = lambda task, record: Crowd(task, record, pace=pace)
    root = tmp / "projects"
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "old.txt").write_text("not needed any more\n", encoding="utf-8")
    (folder / "README.md").write_text("# demo\n", encoding="utf-8")
    (folder / "tasks.yaml").write_text(yaml.safe_dump({"tasks": []}), encoding="utf-8")
    tasks, runs = InMemoryTaskRepository(), InMemoryRunRepository()
    projects = InMemoryProjectRepository(tasks, runs)
    app = create_app(projects_dir=str(root))
    app.state.runtime = FactoryRuntime(
        projects_dir=root, task_store="db", task_repo=tasks, run_repo=runs, project_repo=projects,
        lineup_repo=InMemoryLineupRepository(projects),
        session_repo=InMemorySessionRepository(), note_repo=InMemoryNoteRepository(), session_data=tmp / "sessions",
    )
    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18766)
    parser.add_argument("--project", default="demo")
    parser.add_argument("--dir", help="a folder to keep the projects and sessions in")
    parser.add_argument("--pace", type=float, default=0.4)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        uvicorn.run(make_app(Path(args.dir or tmp), args.project, args.pace), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
