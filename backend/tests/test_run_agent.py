"""RunAgent and report (execution-station Task 13), driven by FakeRunner."""

from __future__ import annotations

from datetime import datetime

import pytest

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.manifest import parse_manifest
from core.execution.report import (
    QA_REPORT_LIMIT,
    CommandRun,
    ExecutionOutcome,
    full_report,
    qa_report,
    rework_feedback,
)
from core.execution.runner_client import ExecResult, FakeRunner, RunnerRejected, RunnerUnavailable
from models.task import Priority, Status, Task

SECRET_BODY = "SECRET_SOURCE_LINE_12345"


def make_task(tid="T1"):
    now = datetime.now()
    return Task(id=tid, title="t", description="d", priority=Priority.MEDIUM, status=Status.PENDING,
                created_at=now, updated_at=now)


def manifest(extra=""):
    return parse_manifest(
        [f"```go path=main.go\npackage main // {SECRET_BODY}\n```\n```go path=go.mod\nmodule x\n```\n" + extra],
        allow=["go", "gofmt"],
    )


@pytest.fixture
def proj(tmp_path):
    (tmp_path / "tasks.yaml").write_text("x")
    return tmp_path


def agent(runner, **over):
    s = templates.get_template("go").model_copy(update={"enabled": True})
    if over:
        s = s.model_copy(update=over)
    return RunAgent("runner", s, runner)


def run(a, proj, m=None, **ctx):
    return a.run(make_task(), {"manifest": m or manifest(), **ctx}, project_path=proj)


def test_all_pass(proj):
    f = FakeRunner(fail_first=False, step_delay_ms=0)
    r = run(agent(f), proj)
    assert r.success and r.meta["passed"] is True and r.error is None
    assert [e[1] for e in f.execs] == [c.argv for c in templates.get_template("go").commands]
    assert r.provider == "sandbox" and r.input_tokens == 0 and r.output_tokens == 0
    assert r.llm_model == "golang:1.27-bookworm"
    assert "通過" in r.output and f.live == set() and len(f.deleted) == 1
    assert f.created[0]["image"] == templates.GO_IMAGE and f.created[0]["label"] == "T1"
    assert f.created[0]["env"]["GOPROXY"] == "off"


def test_required_failure_fails_and_summary_has_command_and_output(proj):
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(2, "main.go:3: undefined: foo\n") if argv[:2] == ["go", "build"] else None)
    r = run(agent(f), proj)
    assert r.success and r.meta["passed"] is False
    fb = r.meta["feedback"]
    assert "go build ./..." in fb and "undefined: foo" in fb and "結束碼 2" in fb
    assert "undefined: foo" in r.meta["report_full"]
    # later commands still ran so the report is complete
    assert len(f.execs) == 4
    assert f.deleted


def test_fail_on_output(proj):
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(0, "main.go\n") if argv[0] == "gofmt" else None)
    r = run(agent(f), proj)
    assert r.meta["passed"] is False and "有輸出" in r.meta["feedback"] and "main.go" in r.meta["feedback"]


def test_suggested_failure_does_not_affect_passed(proj):
    m = manifest('```run-commands\n[["go","run","."],["rm","-rf","x"]]\n```\n')
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(1, "boom") if argv[:2] == ["go", "run"] else None)
    r = run(agent(f), proj, m)
    assert r.meta["passed"] is True
    by = {tuple(c["argv"]): c for c in r.meta["commands"]}
    assert by[("go", "run", ".")]["suggested"] and by[("go", "run", ".")]["exit_code"] == 1
    assert by[("rm", "-rf", "x")]["skipped_reason"] == "未執行：不在允許清單"
    assert ["rm", "-rf", "x"] not in [e[1] for e in f.execs]
    assert "不在允許清單" in r.meta["report_full"]


def test_runner_error_on_create_is_infra_error(proj):
    class Down(FakeRunner):
        def create(self, *a, **k):
            raise RunnerUnavailable("連不上 runner")

    r = run(agent(Down()), proj)
    assert r.success is False and "連不上" in r.error and r.output is None
    assert r.meta["passed"] is False


def test_runner_error_during_exec_still_deletes(proj):
    class Flaky(FakeRunner):
        def exec(self, *a, **k):
            raise RunnerUnavailable("連線中斷")

    f = Flaky(step_delay_ms=0)
    r = run(agent(f), proj)
    assert r.success is False and "連線中斷" in r.error
    assert len(f.deleted) == 1 and f.live == set()


def test_unexpected_exception_still_deletes(proj):
    class Bug(FakeRunner):
        def exec(self, *a, **k):
            raise ValueError("bug")

    f = Bug(step_delay_ms=0)
    r = run(agent(f), proj)
    assert r.success is False and "ValueError" in r.error and f.deleted


def test_delete_failure_is_swallowed(proj):
    class BadDelete(FakeRunner):
        def delete(self, ws):
            raise RunnerRejected("x")

    r = run(agent(BadDelete(fail_first=False, step_delay_ms=0)), proj)
    assert r.success and r.meta["passed"] is True


def test_disabled_settings_or_no_runner_is_an_infrastructure_error(proj):
    f = FakeRunner(step_delay_ms=0)
    r = run(agent(f, enabled=False), proj)
    assert r.success is False and "沒有啟用執行站" in r.error and f.created == []
    off = RunAgent("runner", templates.get_template("go").model_copy(update={"enabled": True}), None)
    r = run(off, proj)
    assert r.success is False and "RUNNER_MODE=off" in r.error


def test_empty_manifest_fails_with_format_help_and_no_runner_call(proj):
    f = FakeRunner(step_delay_ms=0)
    r = run(agent(f), proj, parse_manifest(["no files here"]))
    assert r.success and r.meta["passed"] is False
    assert f.created == [] and "path=" in r.meta["feedback"] and "path=" in r.meta["report_full"]


def test_rejected_paths_reported(proj):
    m = parse_manifest(["```go path=../evil.go\nx\n```\n```go path=ok.go\npackage ok\n```\n"])
    r = run(agent(FakeRunner(fail_first=False, step_delay_ms=0)), proj, m)
    assert r.meta["rejected_paths"] == ["../evil.go"] and "../evil.go" in r.meta["report_full"]


def test_timeout_skips_remaining_commands(proj):
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(-1, "", timed_out=True) if argv[:2] == ["go", "build"] else None)
    r = run(agent(f), proj)
    assert r.meta["passed"] is False
    cmds = r.meta["commands"]
    assert cmds[1]["timed_out"] and cmds[2]["skipped_reason"] == "因逾時未執行" and cmds[3]["skipped_reason"]
    assert len(f.execs) == 2 and "逾時" in r.meta["report_full"]


def test_total_timeout_budget_caps_command_timeout(proj):
    seen = []

    def script(argv):
        return None

    f = FakeRunner(fail_first=False, step_delay_ms=0, script=script)
    orig = f.exec
    f.exec = lambda ws, argv, timeout_s=120, **k: (seen.append(timeout_s), orig(ws, argv, timeout_s=timeout_s))[1]
    run(agent(f, total_timeout_s=30), proj)
    assert seen and max(seen) <= 30


def test_progress_callback(proj):
    events = []
    run(agent(FakeRunner(fail_first=False, step_delay_ms=0)), proj, on_progress=lambda t, i, n: events.append((t, i, n)))
    assert events[0] == ("執行 `gofmt -l .`（1/4）", 1, 4) and events[-1][1:] == (4, 4)


def test_log_has_commands_but_no_source_or_output(proj):
    f = FakeRunner(fail_first=False, step_delay_ms=0,
                   script=lambda argv: ExecResult(1, f"LEAK {SECRET_BODY}") if argv[0] == "go" and argv[1] == "build" else None)
    r = run(agent(f), proj)
    text = open(r.log_path).read()
    assert "go build ./..." in text and "exit=1" in text and "passed: False" in text
    assert SECRET_BODY not in text and "LEAK" not in text
    assert r.log_path.startswith(str(proj / "logs"))


def test_project_folder_untouched_except_logs(proj):
    before = {p.name for p in proj.iterdir()}
    run(agent(FakeRunner(fail_first=False, step_delay_ms=0)), proj)
    assert {p.name for p in proj.iterdir()} == before | {"logs"}


def test_fail_first_fake_gives_rework_then_pass(proj):
    f = FakeRunner(fail_first=True, step_delay_ms=0)
    a = agent(f)
    assert run(a, proj).meta["passed"] is False
    assert run(a, proj).meta["passed"] is True


# ---- report ----


def outcome_with(output, n=3, **kw):
    cmds = [CommandRun(["go", "test", f"./p{i}"], exit_code=1, output=output) for i in range(n)]
    return ExecutionOutcome(passed=False, image="img", files=2, commands=cmds, **kw)


def test_qa_report_respects_limit_and_keeps_summary():
    o = outcome_with("E" * 50_000)
    q = qa_report(o)
    assert len(q) <= QA_REPORT_LIMIT
    assert "go test ./p0" in q and "go test ./p2" in q and "失敗（結束碼 1）" in q
    assert len(full_report(o)) > QA_REPORT_LIMIT


def test_qa_report_equals_full_when_small():
    o = outcome_with("small")
    assert qa_report(o) == full_report(o)


def test_qa_report_keeps_head_and_tail_of_output():
    out = "HEADLINE\n" + "x" * 40_000 + "\nTAILLINE"
    q = qa_report(outcome_with(out, n=1))
    assert "HEADLINE" in q and "TAILLINE" in q


def test_feedback_is_bounded_and_lists_only_required_failures():
    o = outcome_with("Z" * 20_000, n=2)
    o.commands.append(CommandRun(["go", "run", "."], required=False, suggested=True, exit_code=1, output="optional-fail"))
    fb = rework_feedback(o)
    assert len(fb) <= 6100 and "optional-fail" not in fb and "go test ./p0" in fb


# ---- sandbox TTL (RUNNER_TTL_MARGIN_S, Task 27) ----


@pytest.mark.parametrize("value,expected", [(None, 120), ("", 120), ("5", 5), ("1", 4), ("abc", 120), (" 30 ", 30)])
def test_ttl_margin_env(monkeypatch, value, expected):
    import config

    if value is None:
        monkeypatch.delenv("RUNNER_TTL_MARGIN_S", raising=False)
    else:
        monkeypatch.setenv("RUNNER_TTL_MARGIN_S", value)
    assert config.get_runner_ttl_margin_s() == expected
