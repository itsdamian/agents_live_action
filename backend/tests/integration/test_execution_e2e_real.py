"""PM -> SWE -> run seat -> QA against the real runner and the real Go image (execution-station Task 19).

The SWE is a scripted client (the "fake SDK object" of the spec), everything after it is real:
RunAgent, RemoteRunner over HTTP, the runner service in a subprocess and a Docker sandbox from the
pinned golang image. Needs Docker (skipped without it; fails when CI=true). The first run pulls
the golang image (~300 MB).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

import pytest

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.runner_client import RemoteRunner
from models.lineup import BUILTIN_SEATS, Lineup, Seat
from tests.integration.test_runner_client_real import MISSING_IMAGE, runner_service  # noqa: F401  (fixture)
from tests.pipeline_harness import ScriptedClient, make_orchestrator, make_project, make_task

PM, SWE, QA = BUILTIN_SEATS
RUN = Seat("runner", "run", False, "執行", "在沙盒執行建置與測試", "visor")
LINEUP = Lineup("main", (PM, SWE, RUN, QA))
GOOD = templates.mock_manifest("go")
BROKEN = templates.mock_manifest("go", broken=True)


@pytest.fixture(scope="module")
def go_image(runner_service):  # noqa: F811
    import docker

    client = docker.from_env()
    try:
        client.images.get(templates.GO_IMAGE)
    except docker.errors.ImageNotFound:
        client.images.pull(templates.GO_IMAGE)
    return templates.GO_IMAGE


@pytest.fixture(autouse=True)
def _no_sandbox_left_behind(runner_service):  # noqa: F811
    yield
    import docker

    left = docker.from_env().containers.list(all=True, filters={"label": "ala.runner=1"})
    assert not left, f"sandboxes left behind: {[c.short_id for c in left]}"


def build(tmp_path, runner_service, swe_script, *, settings=None, runner=None, project_files=None):  # noqa: F811
    url, token_file = runner_service
    task = make_task()
    project = make_project(tmp_path, [task])
    for rel, text in (project_files or {}).items():
        f = project / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    swe_client = ScriptedClient("Software Engineer", "SWE_agent", swe_script)
    qa_client = ScriptedClient("Quality Assurance", "QA_agent")
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe_client, qa_client=qa_client)
    s = templates.get_template("go").model_copy(update={"enabled": True, **(settings or {})})
    orch._agents["runner"] = RunAgent("runner", s, runner or RemoteRunner(url, token_file), projects_dir=project)
    orch._graph_runner.use_lineup(LINEUP)
    return orch, events, swe_client, qa_client, task, project


def run_task(orch, task):
    return asyncio.run(orch.process_task(task))


def executed(events):
    return [d for e, d in events if e == "run:executed"]


def report_of(project: Path, event: dict) -> str:
    return (project / event["report_path"]).read_text()


def tree_hash(root: Path) -> str:
    """Hash of the project's own files (not what the pipeline itself writes: status, logs, deliverables)."""

    h = hashlib.sha256()
    for dp, dn, fn in os.walk(root):
        rel = Path(dp).relative_to(root).parts
        if rel and rel[0] in ("deliverables", "logs"):
            continue
        dn.sort()
        for f in sorted(fn):
            p = Path(dp) / f
            if not rel and f == "tasks.yaml":
                continue
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


# ---- AC2 ----


def test_ac2_passing_run_reaches_qa_with_the_report(go_image, runner_service, tmp_path):  # noqa: F811
    orch, events, swe, qa, task, project = build(tmp_path, runner_service, [GOOD])
    t = run_task(orch, task)
    assert t.status.value == "done" and t.rework_count == 0
    (ex,) = executed(events)
    assert ex["passed"] is True and ex["files"] == 3
    assert [c["exit_code"] for c in ex["commands"]] == [0, 0, 0, 0]
    prompt = qa.prompts[0]
    assert "execution_report:" in prompt and "# 執行報告" in prompt and "go test ./..." in prompt
    assert "通過" in report_of(project, ex)


# ---- AC3 / AC4 ----


def test_ac3_compile_error_is_sent_back_then_fixed(go_image, runner_service, tmp_path):  # noqa: F811
    orch, events, swe, qa, task, project = build(tmp_path, runner_service, [BROKEN, GOOD])
    t = run_task(orch, task)
    assert t.status.value == "done" and t.rework_count == 1
    first, second = executed(events)
    assert (first["passed"], second["passed"]) == (False, True)
    # the rejection reaches SWE with the failing command and the compiler's output
    assert "review_feedback:" in swe.prompts[1]
    assert "go build ./..." in swe.prompts[1] and "undefined: exclamation" in swe.prompts[1]
    assert "undefined: exclamation" in report_of(project, first)


def test_ac4_failing_every_time_fails_after_three_reworks(go_image, runner_service, tmp_path):  # noqa: F811
    orch, events, swe, qa, task, _ = build(tmp_path, runner_service, [BROKEN] * 5)
    t = run_task(orch, task)
    assert t.status.value == "failed" and t.rework_count == 4
    assert [d["reason"] for e, d in events if e == "task:failed"] == ["RUNNER still failing after 3 reworks"]
    assert len(executed(events)) == 4 and not qa.prompts


# ---- AC5 ----


def test_ac5_runner_not_started(runner_service, tmp_path):  # noqa: F811
    _, token_file = runner_service
    dead = RemoteRunner("http://127.0.0.1:9", token_file)
    orch, events, *_rest = build(tmp_path, runner_service, [GOOD], runner=dead)
    task = _rest[-2]
    t = run_task(orch, task)
    assert t.status.value == "failed" and t.rework_count == 0
    reason = [d["reason"] for e, d in events if e == "task:failed"][0]
    assert "連不上 runner" in reason and not executed(events)


def test_ac5_image_not_in_the_allowlist(go_image, runner_service, tmp_path):  # noqa: F811
    orch, events, *_rest = build(tmp_path, runner_service, [GOOD], settings={"image": "ubuntu:22.04"})
    t = run_task(orch, _rest[-2])
    reason = [d["reason"] for e, d in events if e == "task:failed"][0]
    assert t.status.value == "failed" and t.rework_count == 0
    assert "allowlist" in reason and "ubuntu:22.04" in reason


def test_ac5_image_does_not_exist(go_image, runner_service, tmp_path):  # noqa: F811
    orch, events, *_rest = build(tmp_path, runner_service, [GOOD], settings={"image": MISSING_IMAGE})
    t = run_task(orch, _rest[-2])
    reason = [d["reason"] for e, d in events if e == "task:failed"][0]
    assert t.status.value == "failed" and t.rework_count == 0
    assert "runner" in reason and MISSING_IMAGE in reason


# ---- AC7 ----

EVIL = (
    "```go path=../x\nescape\n```\n"
    "```go path=/etc/cron.d/evil\nabs\n```\n"
    "```go path=.env\nTOKEN=stolen\n```\n"
    "```go path=.git/config\nx\n```\n"
    "```go path=agents/pwn.yaml\nx\n```\n"
)


def test_ac7_secrets_stay_out_and_evil_paths_are_rejected(go_image, runner_service, tmp_path):  # noqa: F811
    files = {
        ".env": "ANTHROPIC_API_KEY=sk-secret\n",
        ".git/config": "[core]\n",
        "agents/SWE_agent.yaml": "name: x\n",
        "notes/readme.txt": "visible\n",
    }
    ls = '```run-commands\n[["ls", "-aR", "."]]\n```\n'
    orch, events, swe, qa, task, project = build(
        tmp_path, runner_service, [GOOD + EVIL + ls], project_files=files,
        settings={"suggest_allow": ["go", "gofmt", "ls"]})
    before = tree_hash(project)
    t = run_task(orch, task)
    after = tree_hash(project)
    assert t.status.value == "done"
    assert before == after  # the project's own files are identical before and after
    (ex,) = executed(events)
    report = report_of(project, ex)
    listing = report.split("ls -aR .", 2)[-1]
    assert "readme.txt" in listing and "hello.go" in listing  # a project file and a manifest file are there
    assert ".env" not in listing.replace("被拒絕", "") and "sk-secret" not in report and "stolen" not in report
    assert "SWE_agent.yaml" not in listing and "config" not in listing  # no .git, no agents/
    # the rejected paths are listed in the report with their reason
    for path in ("../x", "/etc/cron.d/evil", ".env", ".git/config", "agents/pwn.yaml"):
        assert f"`{path}`" in report
    assert ex["rejected_paths"] == ["../x", "/etc/cron.d/evil", ".env", ".git/config", "agents/pwn.yaml"]
    assert not (tmp_path / "x").exists() and not Path("/etc/cron.d/evil").exists()


# ---- AC8 ----


def test_ac8_suggested_commands(go_image, runner_service, tmp_path):  # noqa: F811
    suggestions = '```run-commands\n[["go", "vet", "./..."], ["go", "run", "missing.go"], ["rm", "-rf", "."]]\n```\n'
    orch, events, swe, qa, task, project = build(tmp_path, runner_service, [GOOD + suggestions])
    t = run_task(orch, task)
    # a failing suggested command does not send the work back by itself
    assert t.status.value == "done" and t.rework_count == 0
    (ex,) = executed(events)
    assert ex["passed"] is True
    by = {tuple(c["argv"]): c for c in ex["commands"] if c["suggested"]}
    assert by[("go", "vet", "./...")]["exit_code"] == 0
    assert by[("go", "run", "missing.go")]["exit_code"] != 0
    assert by[("rm", "-rf", ".")]["skipped_reason"] == "未執行：不在允許清單"
    report = report_of(project, ex)
    assert "未執行：不在允許清單" in report and "go run missing.go" in report
    assert "未通過" not in report.split("\n")[2]  # the summary line says the run passed
