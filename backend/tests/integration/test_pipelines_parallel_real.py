"""AC-MP1: two lines, each with its own run seat, each running a task at the same time against the
real runner and the real Go image (live-action-hud plan 10.2a; Task 47).

Both sandboxes exist at once, both runs pass, and no sandbox is left behind. Needs Docker (skipped
without it; fails when CI=true).
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

from agents.run_agent import RunAgent
from core.execution import templates
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.swe_agent import SWEAgent
from core.execution.runner_client import RemoteRunner
from core.llm_client import MockLLMClient
from core.pipeline import PipelineOrchestrator
from core.project_pipelines import ProjectPipelines
from models.lineup import DEFAULT_LINEUP
from tests.integration.test_execution_e2e_real import GOOD, LINEUP, go_image  # noqa: F401  (fixture)
from tests.integration.test_runner_client_real import runner_service  # noqa: F401  (fixture)
from tests.pipeline_harness import ScriptedClient, _make_config, make_project, make_task

FAST = replace(LINEUP, pipeline_id="fast")


def _sandboxes() -> list[str]:
    import docker

    # sparse: no per-container inspect, so a sandbox removed while listing is not an error.
    return [c.id for c in docker.from_env().containers.list(all=True, sparse=True, filters={"label": "ala.runner=1"})]


class SandboxWatch:
    """Polls Docker in a thread: the most runner sandboxes seen at the same time."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        import docker

        while not self._stop.is_set():
            try:
                self.peak = max(self.peak, len(_sandboxes()))
            except docker.errors.APIError:
                pass
            self._stop.wait(0.05)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join()


def test_ac_mp1_two_lines_run_their_sandboxes_at_the_same_time(go_image, runner_service, tmp_path):  # noqa: F811
    url, token_file = runner_service
    on_main, on_fast = make_task("task-main"), make_task("task-fast", pipeline_id="fast")
    project = make_project(tmp_path, [on_main, on_fast])
    events: list[tuple[str, dict, str]] = []
    agents_of: dict[str, dict] = {}

    def factory(pipeline_id: str):
        # Every line its own agents, the run seat included (as the runtime builds them, Task 45).
        pm = PMAgent(_make_config("PM_agent", "Project Manager"),
                     llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0)
        swe = SWEAgent(_make_config("SWE_agent", "Software Engineer"),
                       llm_client=ScriptedClient("Software Engineer", "SWE_agent", [GOOD]), retry_wait_multiplier=0)
        qa = QAAgent(_make_config("QA_agent", "Quality Assurance"),
                     llm_client=ScriptedClient("Quality Assurance", "QA_agent"), retry_wait_multiplier=0)
        settings = templates.get_template("go").model_copy(update={"enabled": True})
        runner = RunAgent("runner", settings, RemoteRunner(url, token_file), projects_dir=project)
        agents_of[pipeline_id] = {"pm": pm, "swe": swe, "qa": qa, "runner": runner}
        return PipelineOrchestrator(
            project.name, project, pm, swe, qa,
            on_event=lambda e, d: events.append((e, d, pipeline_id)),
            write_status=True, write_deliverables=False, engine="langgraph",
            lineup=replace(DEFAULT_LINEUP, pipeline_id=pipeline_id),
        )

    pipes = ProjectPipelines(project.name, factory)
    pipes.agents_for = lambda pid, agents: agents_of[pid]
    pipes.adopt_lines([LINEUP, FAST], {})
    assert pipes.orchestrator("main")._agents["runner"] is not pipes.orchestrator("fast")._agents["runner"]

    async def scenario():
        pipes.start()
        pipes.enqueue(on_main)
        pipes.enqueue(on_fast)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 600
        while sum(e in ("task:completed", "task:failed") for e, _, _ in events) < 2:
            assert loop.time() < deadline, "the two tasks did not finish"
            await asyncio.sleep(0.05)
        await pipes.stop()

    with SandboxWatch() as watch:
        asyncio.run(scenario())

    finished = {d["task"]["id"]: (e, line) for e, d, line in events if e in ("task:completed", "task:failed")}
    assert finished == {"task-main": ("task:completed", "main"), "task-fast": ("task:completed", "fast")}
    ran = sorted((line, d["passed"]) for e, d, line in events if e == "run:executed")
    assert ran == [("fast", True), ("main", True)]
    assert watch.peak >= 2, f"the two sandboxes never existed at once (peak {watch.peak})"
    assert not _sandboxes()
