"""Several run seats in one line (live-action-hud plan 10.2a E-c3, Task 40b).

Each run seat has its own settings (Task 40a), e.g. a Go one and a Java one: the maker in front is told
about every template, the Mock writes one manifest for all of them, every run seat runs in seat order,
a failing one sends the work back to the nearest maker, and QA reads every report. With no run seat,
or one, nothing changes (the existing tests pin those prompts word for word).
"""

from __future__ import annotations

import asyncio

from agents.base_agent import FILE_MANIFEST_NOTE, file_manifest_marker, file_manifest_note
from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import ExecResult, FakeRunner
from core.llm_client import MockLLMClient
from models.lineup import BUILTIN_SEATS, Lineup, Seat, execution_mode_for
from tests.pipeline_harness import ScriptedClient, make_orchestrator, make_project, make_task

PM, SWE, QA = BUILTIN_SEATS
GO_RUN = Seat("go-run", "run", False, "Go 執行", "跑 Go", "visor")
JAVA_RUN = Seat("java-run", "run", False, "Java 執行", "跑 Java", "visor")
REVIEW = Seat("review", "check", False, "審查", "看程式", "glasses")
BOTH = Lineup("main", (PM, SWE, GO_RUN, JAVA_RUN, QA))
BOTH_MANIFEST = templates.mock_manifest("go") + templates.mock_manifest("java")


def settings(template: str):
    return templates.get_template(template).model_copy(update={"enabled": True})


# ---- prompt modes ----


def test_modes_with_no_run_seat_or_one_are_unchanged():
    plain = Lineup("main", (PM, SWE, QA))
    assert execution_mode_for(plain, "swe", {"x": "go"}) is None
    one = Lineup("main", (PM, SWE, GO_RUN, QA))
    assert execution_mode_for(one, "swe", "go") == ("manifest", "go")  # the old single-template form
    assert execution_mode_for(one, "swe", {"go-run": "go"}) == ("manifest", "go")
    assert execution_mode_for(one, "qa", {"go-run": "go"}) == ("report", "go")
    assert execution_mode_for(one, "pm", {"go-run": "go"}) == ("manifest", "go")


def test_two_run_seats_join_their_templates_in_seat_order_each_once():
    t = {"go-run": "go", "java-run": "java"}
    assert execution_mode_for(BOTH, "swe", t) == ("manifest", "go,java")
    assert execution_mode_for(BOTH, "qa", t) == ("report", "go,java")
    twice = Lineup("main", (PM, SWE, GO_RUN, Seat("go-2", "run", False, "Go 2", "跑", "visor"), QA))
    assert execution_mode_for(twice, "swe", {"go-run": "go", "go-2": "go"}) == ("manifest", "go")


def test_a_seat_between_two_run_seats_only_sees_its_side():
    middle = Lineup("main", (PM, SWE, GO_RUN, REVIEW, Seat("fix", "make", False, "修", "修", "cap"), JAVA_RUN, QA))
    t = {"go-run": "go", "java-run": "java"}
    assert execution_mode_for(middle, "swe", t) == ("manifest", "go,java")
    assert execution_mode_for(middle, "review", t) == ("report", "go")
    assert execution_mode_for(middle, "fix", t) == ("manifest", "java")
    assert execution_mode_for(middle, "qa", t) == ("report", "go,java")


# ---- the note ----


def test_one_template_gives_exactly_the_old_note():
    old = FILE_MANIFEST_NOTE["en"].format(marker=file_manifest_marker("go")) + " " + templates.TEMPLATE_HINTS["go"]["en"]
    assert file_manifest_note("go") == old
    assert file_manifest_note("custom") == FILE_MANIFEST_NOTE["en"].format(marker=file_manifest_marker("custom"))


def test_two_templates_carry_both_hints_and_the_joined_marker():
    note = file_manifest_note("go,java", "zh")
    assert "[[FILE_MANIFEST template=go,java]]" in note
    assert templates.TEMPLATE_HINTS["go"]["zh"] in note and templates.TEMPLATE_HINTS["java"]["zh"] in note
    assert note.index(templates.TEMPLATE_HINTS["go"]["zh"]) < note.index(templates.TEMPLATE_HINTS["java"]["zh"])


# ---- the Mock ----


def test_the_mock_swe_writes_one_manifest_for_every_template(monkeypatch):
    monkeypatch.delenv("MOCK_RUN_FAIL_FIRST", raising=False)
    client = MockLLMClient(role="Software Engineer", name="SWE_agent")
    out = client.call("implement", system_prompt="be good\n\n" + file_manifest_marker("go,java"))
    for path in ("go.mod", "hello.go", "pom.xml", "src/main/java/hello/Hello.java"):
        assert f"path={path}" in out
    single = client.call("implement", system_prompt=file_manifest_marker("go"))
    assert "path=go.mod" in single and "pom.xml" not in single


def test_fail_first_breaks_every_template_once(monkeypatch):
    monkeypatch.setenv("MOCK_RUN_FAIL_FIRST", "1")
    client = MockLLMClient(role="Software Engineer", name="SWE_agent")
    first = client.call("implement", system_prompt=file_manifest_marker("go,java"))
    assert templates.mock_manifest("go", broken=True) in first and templates.mock_manifest("java", broken=True) in first
    again = client.call("REWORK: fix it", system_prompt=file_manifest_marker("go,java"))
    assert again.endswith(BOTH_MANIFEST)


# ---- the line ----


def build(tmp_path, runner, swe_script, lineup=BOTH):
    swe = ScriptedClient("Software Engineer", "SWE_agent", swe_script)
    qa = ScriptedClient("Quality Assurance", "QA_agent")
    task = make_task()
    project = make_project(tmp_path, [task])
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe, qa_client=qa)
    orch._agents["go-run"] = RunAgent("go-run", settings("go"), runner, projects_dir=project)
    orch._agents["java-run"] = RunAgent("java-run", settings("java"), runner, projects_dir=project)
    orch._graph_runner.use_lineup(lineup)
    orch._set_execution_modes(lineup)
    return orch, events, swe, qa, task


def executed(events):
    return [(d["station"], d["attempt"], d["passed"]) for e, d in events if e == "run:executed"]


def test_both_run_seats_run_in_order_with_their_own_image_and_qa_reads_both_reports(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, swe, qa, task = build(tmp_path, f, [BOTH_MANIFEST] * 3)
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done" and t.rework_count == 0
    assert executed(events) == [("go-run", 1, True), ("java-run", 1, True)]
    assert [c["image"] for c in f.created] == [templates.GO_IMAGE, templates.JAVA_IMAGE]
    first_cmds = [argv[0] for ws, argv in f.execs]
    assert first_cmds[:4] == ["gofmt", "go", "go", "go"] and first_cmds[4:] == ["mvn", "mvn"]
    # the maker was told about both templates, the reviewer reads both reports in seat order
    assert orch._agents["swe"].execution_mode == ("manifest", "go,java")
    qa_prompt = qa.prompts[-1]
    assert "執行站「Go 執行」（go-run）" in qa_prompt and "執行站「Java 執行」（java-run）" in qa_prompt
    assert qa_prompt.index("Go 執行") < qa_prompt.index("Java 執行")


def test_the_second_run_seat_failing_sends_the_work_back_to_swe_then_both_run_again(tmp_path):
    state = {"mvn_failed": False}

    def java_fails_once(argv):
        if argv[0] == "mvn" and not state["mvn_failed"]:
            state["mvn_failed"] = True
            return ExecResult(1, "[ERROR] Hello.java:[3,5] cannot find symbol\n")
        return None

    f = FakeRunner(fail_first=False, step_delay_ms=0, script=java_fails_once)
    orch, events, swe, qa, task = build(tmp_path, f, [BOTH_MANIFEST] * 3)
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done" and t.rework_count == 1
    assert executed(events) == [("go-run", 1, True), ("java-run", 1, False), ("go-run", 2, True), ("java-run", 2, True)]
    assert len(swe.prompts) == 2 and "cannot find symbol" in swe.prompts[1]
    assert f.live == set()


def test_the_first_run_seat_failing_stops_before_the_second(tmp_path):
    state = {"failed": False}

    def go_build_fails_once(argv):
        if argv[:2] == ["go", "build"] and not state["failed"]:
            state["failed"] = True
            return ExecResult(2, "./hello.go:3: undefined: x\n")
        return None

    f = FakeRunner(fail_first=False, step_delay_ms=0, script=go_build_fails_once)
    orch, events, swe, qa, task = build(tmp_path, f, [BOTH_MANIFEST] * 3)
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done" and t.rework_count == 1
    assert executed(events) == [("go-run", 1, False), ("go-run", 2, True), ("java-run", 1, True)]


def test_one_run_seat_qa_report_is_the_plain_report_as_before(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, swe, qa, task = build(tmp_path, f, [templates.mock_manifest("go")] * 3,
                                        lineup=Lineup("main", (PM, SWE, GO_RUN, QA)))
    t = asyncio.run(orch.process_task(task))
    assert t.status.value == "done"
    assert "執行站「" not in qa.prompts[-1]  # no headings with a single report
