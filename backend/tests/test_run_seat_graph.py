"""The run (execution) seat in the pipeline graph, driven by FakeRunner (execution-station Task 14)."""

from __future__ import annotations

import asyncio

import pytest

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import ExecResult, FakeRunner, RunnerUnavailable
from core.pipeline_graph import (
    gate_seat_index,
    make_seat_router,
    prev_maker,
    seat_paths,
    _rework_targets,
)
from models.lineup import BUILTIN_SEATS, Lineup, Seat
from models.task import Approval
from tests.pipeline_harness import (
    ScriptedClient,
    make_orchestrator,
    make_project,
    make_task,
    run_with_gate_actions,
)

PM, SWE, QA = BUILTIN_SEATS
RUN = Seat("runner", "run", False, "執行", "在沙盒執行建置與測試", "visor")
LINEUP = Lineup("main", (PM, SWE, RUN, QA))

GOOD = "```go path=main.go\npackage main\n\nfunc main() {}\n```\n```go path=go.mod\nmodule x\n```\n"
OTHER = GOOD.replace("func main() {}", "func main() { println(1) }")


def go_settings():
    s = templates.get_template("go")
    return s.model_copy(update={"enabled": True})


def build(tmp_path, runner, *, swe_script=None, approval=None, lineup=LINEUP, live=False):
    swe_client = ScriptedClient("Software Engineer", "SWE_agent", swe_script or [GOOD] * 10)
    task = make_task(**({"approval": approval} if approval else {}))
    project = make_project(tmp_path, [task])
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe_client)
    orch._agents["runner"] = RunAgent("runner", go_settings(), runner, projects_dir=project)
    orch._graph_runner.use_lineup(lineup)
    live_events: list = []
    if live:
        orch._on_live_event = lambda e, d: live_events.append((e, d))
    return orch, events, live_events, swe_client, task, project


def fail_build(argv):
    return ExecResult(2, "main.go:3: undefined: foo\n") if argv[:2] == ["go", "build"] else None


def run_task(orch, task):
    return asyncio.run(orch.process_task(task))


def station_order(events):
    return [d["station"] for e, d in events if e == "station:update" and d["status"] == "working"]


def test_passing_run_goes_straight_to_qa(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, _, swe, task, project = build(tmp_path, f)
    t = run_task(orch, task)
    assert t.status.value == "done" and t.rework_count == 0
    assert station_order(events) == ["pm", "swe", "runner", "qa"]
    executed = [d for e, d in events if e == "run:executed"]
    assert len(executed) == 1
    d = executed[0]
    assert (d["station"], d["attempt"], d["passed"], d["files"]) == ("runner", 1, True, 2)
    assert d["report_path"].endswith("_runner_report.md") and [c["argv"][0] for c in d["commands"]][:2] == ["gofmt", "go"]
    assert "output" not in d["commands"][0]
    assert f.live == set() and len(f.deleted) == 1
    # the deliverable is the full report; QA sees the report through upstream
    assert (project / d["report_path"]).read_text().startswith("# 執行報告")


def test_ac3_first_failure_then_pass_costs_one_rework(tmp_path):
    f = FakeRunner(fail_first=True, step_delay_ms=0)
    orch, events, _, swe, task, _ = build(tmp_path, f, swe_script=[GOOD, OTHER])
    t = run_task(orch, task)
    assert t.status.value == "done" and t.rework_count == 1
    assert station_order(events) == ["pm", "swe", "runner", "swe", "runner", "qa"]
    reworks = [d for e, d in events if e == "station:update" and d["status"] == "rework"]
    assert [d["station"] for d in reworks] == ["swe"]
    executed = [d for e, d in events if e == "run:executed"]
    assert [(d["attempt"], d["passed"]) for d in executed] == [(1, False), (2, True)]
    # SWE got the failing report as rejection feedback
    assert "review_feedback:" in swe.prompts[1] and "syntax error" in swe.prompts[1]
    assert len(f.created) == 2 and len(f.deleted) == 2


def test_ac4_failing_every_time_fails_the_task_with_reason(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0, script=fail_build)
    orch, events, _, _, task, _ = build(tmp_path, f)
    t = run_task(orch, task)
    assert t.status.value == "failed" and t.rework_count == 4
    failed = [d for e, d in events if e == "task:failed"]
    assert failed[0]["reason"] == "RUNNER still failing after 3 reworks"
    assert len([1 for e, _ in events if e == "run:executed"]) == 4
    assert "qa" not in station_order(events)
    assert f.live == set()


def test_ac5_runner_error_fails_without_rework(tmp_path):
    class Down(FakeRunner):
        def create(self, *a, **k):
            raise RunnerUnavailable("連不上 runner（http://runner:8000）")

    orch, events, _, _, task, _ = build(tmp_path, Down())
    t = run_task(orch, task)
    assert t.status.value == "failed" and t.rework_count == 0
    failed = [d for e, d in events if e == "task:failed"]
    assert "連不上 runner" in failed[0]["reason"]
    assert not [1 for e, d in events if e == "station:update" and d["status"] == "rework"]
    assert not [1 for e, _ in events if e == "run:executed"]


def test_empty_manifest_sends_format_help_back_to_swe(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, _, swe, task, _ = build(tmp_path, f, swe_script=["just prose, no files", GOOD])
    t = run_task(orch, task)
    assert t.status.value == "done" and t.rework_count == 1
    assert "path=" in swe.prompts[1] and len(f.created) == 1


def test_later_make_output_overrides_earlier_files(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, *_ = build(tmp_path, f)
    runner = orch._graph_runner
    task = make_task()
    task.swe_output = GOOD
    state = {"outputs": {}}
    m = runner._run_manifest(RUN, LINEUP, state, task)
    assert set(m.files) == {"main.go", "go.mod"}


def test_live_phases_for_run_seat(tmp_path):
    f = FakeRunner(fail_first=True, step_delay_ms=20)
    orch, _, live, _, task, _ = build(tmp_path, f, swe_script=[GOOD, OTHER], live=True)
    run_task(orch, task)
    phases = [(d["phase"], d["text"], d["step"], d["passed"]) for e, d in live
              if e == "agent:phase" and d["station"] == "runner"]
    assert phases[0] == ("intake", "收到 2 個檔案", 1, None)
    assert phases[1][:2] == ("exec", "準備沙盒…")
    execs = [t for p, t, *_ in phases if p == "exec"]
    assert "執行 `gofmt -l .`（1/4）" in execs and "執行 `go test ./...`（4/4）" in execs
    verdicts = [(p, t, ps) for p, t, _, ps in phases if p == "verdict"]
    assert verdicts[0] == ("verdict", "退件 → SWE", False)
    assert verdicts[-1][2] is True and verdicts[-1][1] == "檢查通過"
    # exec progress arrives in order, before the verdict of the same pass
    first_verdict = next(i for i, (p, *_ ) in enumerate(phases) if p == "verdict")
    assert [p for p, *_ in phases[:first_verdict]].count("exec") >= 5


def test_phase_events_do_not_reach_on_event(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, live, *_ = build(tmp_path, f, live=True)
    run_task(orch, task=make_task())
    assert not [1 for e, _ in events if e == "agent:phase"]


def test_after_qa_gate_waits_after_qa_not_after_run(tmp_path):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, _, _, task, _ = build(tmp_path, f, approval=Approval.AFTER_QA)
    waiting = []
    t = asyncio.run(run_with_gate_actions(orch, task, [("approve", "")],
                                          on_pause=lambda o, tk: waiting.append(o._awaiting[tk.id]["station"])))
    assert t.status.value == "done" and waiting == ["qa"]
    gate = [d for e, d in events if e == "task:awaiting_approval"]
    assert len(gate) == 1


def test_after_qa_gate_is_after_run_when_there_is_no_check(tmp_path):
    lineup = Lineup("main", (PM, SWE, RUN))
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, _, _, _, task, _ = build(tmp_path, f, approval=Approval.AFTER_QA, lineup=lineup)
    waiting = []
    t = asyncio.run(run_with_gate_actions(orch, task, [("approve", "")],
                                          on_pause=lambda o, tk: waiting.append(o._awaiting[tk.id]["station"])))
    assert t.status.value == "done" and waiting == ["runner"]


def test_reject_at_gate_after_run_goes_back_to_swe(tmp_path):
    lineup = Lineup("main", (PM, SWE, RUN))
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    orch, events, _, _, task, _ = build(tmp_path, f, approval=Approval.AFTER_QA, lineup=lineup,
                                        swe_script=[GOOD, OTHER])
    t = asyncio.run(run_with_gate_actions(orch, task, [("reject", "no"), ("approve", "")]))
    assert t.status.value == "done" and t.rework_count == 1
    assert station_order(events) == ["pm", "swe", "runner", "swe", "runner"]


# ---- routing functions ----


def test_run_is_a_rejecting_seat_but_not_a_check_for_the_gate():
    assert gate_seat_index(LINEUP, "after_qa") == 3  # QA, the only check
    assert gate_seat_index(Lineup("main", (PM, SWE, RUN)), "after_qa") == 2
    assert gate_seat_index(LINEUP, "after_swe") == 1
    assert prev_maker(LINEUP, 2) == "swe"
    assert _rework_targets(Lineup("main", (PM, SWE, RUN))) == ["swe"]


def test_seat_paths_and_router_for_run():
    assert seat_paths(LINEUP, 2) == ["rework", "qa", "fail"]
    route = make_seat_router(LINEUP, 2)
    base = {"approval": "none"}
    assert route({**base, "run_passed": True}) == "qa"
    assert route({**base, "run_passed": False}) == "rework"
    assert route({**base}) == "rework"
    assert route({**base, "run_passed": True, "error": "x"}) == "fail"
    assert route({**base, "error": "x", "run_passed": False}) == "fail"


def test_run_passed_is_independent_of_check_passed():
    # A stale check verdict can not decide a run seat, and vice versa.
    route = make_seat_router(LINEUP, 2)
    assert route({"approval": "none", "check_passed": True, "qa_passed": True}) == "rework"
    qa_route = make_seat_router(LINEUP, 3)
    assert qa_route({"approval": "none", "qa_passed": False, "run_passed": True}) == "rework"
