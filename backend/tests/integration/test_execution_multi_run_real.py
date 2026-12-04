"""AC-MP4 (one line): a Go run seat and a Java run seat in the same line, each with its own settings,
against the real runner and the real images (live-action-hud plan 10.2a, Task 40b).

Needs Docker (skipped without it; fails when CI=true). The Java image is built if missing.
"""

from __future__ import annotations

import asyncio

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import RemoteRunner
from models.lineup import BUILTIN_SEATS, Lineup, Seat
from tests.integration.test_execution_e2e_real import go_image  # noqa: F401  (fixture)
from tests.integration.test_java_template_real import java_image  # noqa: F401  (fixture)
from tests.integration.test_runner_client_real import runner_service  # noqa: F401  (fixture)
from tests.pipeline_harness import ScriptedClient, make_orchestrator, make_project, make_task

PM, SWE, QA = BUILTIN_SEATS
GO_RUN = Seat("go-run", "run", False, "Go 執行", "跑 Go", "visor")
JAVA_RUN = Seat("java-run", "run", False, "Java 執行", "跑 Java", "visor")
LINEUP = Lineup("main", (PM, SWE, GO_RUN, JAVA_RUN, QA))
GOOD = templates.mock_manifest("go") + templates.mock_manifest("java")
JAVA_BROKEN = templates.mock_manifest("go") + templates.mock_manifest("java", broken=True)


def _left():
    import docker

    return docker.from_env().containers.list(all=True, filters={"label": "ala.runner=1"})


def build(tmp_path, runner_service, swe_script):  # noqa: F811
    url, token_file = runner_service
    task = make_task()
    project = make_project(tmp_path, [task])
    swe = ScriptedClient("Software Engineer", "SWE_agent", swe_script)
    qa = ScriptedClient("Quality Assurance", "QA_agent")
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe, qa_client=qa)
    runner = RemoteRunner(url, token_file)
    for seat, template in ((GO_RUN, "go"), (JAVA_RUN, "java")):
        s = templates.get_template(template).model_copy(update={"enabled": True})
        orch._agents[seat.id] = RunAgent(seat.id, s, runner, projects_dir=project)
    orch._graph_runner.use_lineup(LINEUP)
    orch._set_execution_modes(LINEUP)
    return orch, events, swe, qa, task


def runs(events):
    return [(d["station"], d["attempt"], d["passed"], [c["argv"][0] for c in d["commands"]])
            for e, d in events if e == "run:executed"]


def test_go_then_java_both_pass_in_their_own_sandboxes(go_image, java_image, runner_service, tmp_path):  # noqa: F811
    orch, events, swe, qa, task = build(tmp_path, runner_service, [GOOD])
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done" and t.rework_count == 0, runs(events)
    assert runs(events) == [
        ("go-run", 1, True, ["gofmt", "go", "go", "go"]),
        ("java-run", 1, True, ["mvn", "mvn"]),
    ]
    assert "Go 執行" in qa.prompts[-1] and "Java 執行" in qa.prompts[-1]
    assert not _left()


def test_a_java_compile_error_goes_back_to_swe_and_both_pass_after_the_fix(go_image, java_image, runner_service, tmp_path):  # noqa: F811
    orch, events, swe, qa, task = build(tmp_path, runner_service, [JAVA_BROKEN, GOOD])
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done" and t.rework_count == 1, runs(events)
    assert [(s, a, p) for s, a, p, _ in runs(events)] == [
        ("go-run", 1, True), ("java-run", 1, False), ("go-run", 2, True), ("java-run", 2, True),
    ]
    assert "Hello.java" in swe.prompts[1]  # the real javac message reached SWE
    assert not _left()
