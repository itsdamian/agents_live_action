"""Prompt notes and Mock manifests for lineups with a run seat (execution-station Task 15).

The AC1 tests pin that the default lineup (and every lineup without a run seat) is unchanged.
"""

from __future__ import annotations

import asyncio

import pytest

from agents.base_agent import (
    EXECUTION_REPORT_NOTE,
    FILE_MANIFEST_NOTE,
    NO_EXECUTION_NOTE,
    file_manifest_marker,
)
from agents.custom_agent import CustomAgent, custom_agent_config
from agents.qa_agent import QAAgent
from agents.run_agent import RunAgent
from agents.swe_agent import SWEAgent
from core.execution import templates
from core.execution.manifest import parse_manifest
from core.execution.runner_client import FakeRunner
from core.llm_client import MockLLMClient
from models.agent import AgentConfig
from models.lineup import BUILTIN_SEATS, Lineup, Seat, execution_mode_for
from tests.pipeline_harness import ScriptedClient, make_orchestrator, make_project, make_task

PM, SWE, QA = BUILTIN_SEATS
RUN = Seat("runner", "run", False, "執行", "在沙盒執行建置與測試", "visor")
DESIGNER = Seat("designer", "make", False, "設計", "d", "beret")
SEC = Seat("security", "check", False, "資安", "s", "antenna")


class RealishClient(MockLLMClient):
    """A Mock that claims not to be one, to see the notes a real LLM would get."""

    @property
    def is_mock(self) -> bool:
        return False


def cfg(name, role, prompt="base prompt"):
    return AgentConfig(name=name, role=role, description="d", llm_provider="mock", llm_model="m",
                       api_key_env="", system_prompt=prompt)


def swe_agent(real=False):
    c = (RealishClient if real else MockLLMClient)(role="Software Engineer", name="SWE_agent")
    return SWEAgent(cfg("SWE_agent", "Software Engineer"), llm_client=c, retry_wait_multiplier=0)


def qa_agent(real=False):
    c = (RealishClient if real else MockLLMClient)(role="Quality Assurance", name="QA_agent")
    return QAAgent(cfg("QA_agent", "Quality Assurance"), llm_client=c, retry_wait_multiplier=0)


# ---- AC1: nothing changes without a run seat ----


@pytest.mark.parametrize("real", [False, True])
def test_default_system_prompts_unchanged(real):
    for agent in (swe_agent(real), qa_agent(real)):
        assert agent.execution_mode is None
        out = agent.with_no_execution_note("base prompt")
        assert out == ("base prompt\n\n" + NO_EXECUTION_NOTE["en"] if real else "base prompt")
        assert agent.with_no_execution_note("base", "zh") == (f"base\n\n{NO_EXECUTION_NOTE['zh']}" if real else "base")


def test_mock_swe_output_unchanged_without_marker(monkeypatch):
    monkeypatch.delenv("MOCK_RUN_FAIL_FIRST", raising=False)
    out = swe_agent().llm_client.call("do it", "base prompt")
    assert out.startswith("[MOCK MODE] SWE implementation\nTask: do it\n```python\ndef solution()")
    assert "path=" not in out


def test_mock_fail_first_flag_alone_changes_nothing(monkeypatch):
    monkeypatch.setenv("MOCK_RUN_FAIL_FIRST", "1")
    out = swe_agent().llm_client.call("do it", "base prompt")
    assert "```python" in out and "path=" not in out


@pytest.mark.parametrize("lineup", [Lineup("main", BUILTIN_SEATS), Lineup("main", (PM, DESIGNER, SWE, QA)),
                                    Lineup("main", (PM, SWE, QA, SEC))])
def test_no_mode_without_run_seat(lineup):
    for seat in lineup.seats:
        assert execution_mode_for(lineup, seat.id, "go") is None


def test_default_graph_prompts_and_events_unchanged_with_a_run_agent_registered_elsewhere(tmp_path):
    # A full default-lineup run: SWE sees no manifest marker and no execution_report context.
    swe_client = ScriptedClient("Software Engineer", "SWE_agent")
    qa_client = ScriptedClient("Quality Assurance", "QA_agent")
    project = make_project(tmp_path, [make_task()])
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe_client, qa_client=qa_client)
    asyncio.run(orch.process_task(make_task()))
    assert "FILE_MANIFEST" not in swe_client.prompts[0] and "execution_report" not in qa_client.prompts[0]
    assert "path=" not in swe_client.prompts[0]


# ---- modes by position ----


def test_execution_mode_by_position():
    lineup = Lineup("main", (PM, SWE, RUN, QA))
    assert execution_mode_for(lineup, "swe", "go") == ("manifest", "go")
    assert execution_mode_for(lineup, "pm", "go") == ("manifest", "go")
    assert execution_mode_for(lineup, "qa", "go") == ("report", "go")
    assert execution_mode_for(lineup, "runner", "go") is None
    assert execution_mode_for(lineup, "swe", None) is None
    after = Lineup("main", (PM, SWE, RUN, QA, SEC))
    assert execution_mode_for(after, "security", "go") == ("report", "go")
    late_make = Lineup("main", (PM, SWE, RUN, DESIGNER, QA))
    assert execution_mode_for(late_make, "designer", "go") is None
    before_check = Lineup("main", (PM, SWE, QA, RUN))
    assert execution_mode_for(before_check, "qa", "go") is None


def test_real_llm_notes_by_mode():
    swe, qa = swe_agent(real=True), qa_agent(real=True)
    swe.execution_mode = ("manifest", "go")
    qa.execution_mode = ("report", "go")
    s = swe.with_no_execution_note("base prompt")
    assert FILE_MANIFEST_NOTE["en"].split("{marker}")[0] in s and file_manifest_marker("go") in s
    assert NO_EXECUTION_NOTE["en"] not in s
    q = qa.with_no_execution_note("base prompt", "zh")
    assert q == f"base prompt\n\n{EXECUTION_REPORT_NOTE['zh']}" and NO_EXECUTION_NOTE["zh"] not in q
    assert "path=" in swe.with_no_execution_note("x", "zh") and "{marker}" not in swe.with_no_execution_note("x", "zh")


def test_mock_agents_get_only_the_marker():
    swe, qa = swe_agent(), qa_agent()
    swe.execution_mode = ("manifest", "go")
    qa.execution_mode = ("report", "go")
    assert swe.with_no_execution_note("base prompt") == f"base prompt\n\n{file_manifest_marker('go')}"
    assert qa.with_no_execution_note("base prompt") == "base prompt"


def test_custom_make_gets_the_manifest_note():
    seat = DESIGNER
    client = RealishClient(role="custom", name="designer", role_key="make")
    a = CustomAgent(seat, custom_agent_config(seat, "be a designer"), llm_client=client, retry_wait_multiplier=0)
    a.execution_mode = ("manifest", "go")
    assert "path=" in a.system_prompt()
    a.execution_mode = None
    assert NO_EXECUTION_NOTE["zh"] in a.system_prompt()


# ---- Mock manifest ----


def test_mock_swe_emits_minimal_go_manifest_when_marked(monkeypatch):
    monkeypatch.delenv("MOCK_RUN_FAIL_FIRST", raising=False)
    sys_prompt = f"base\n\n{file_manifest_marker('go')}"
    out = swe_agent().llm_client.call("do it", sys_prompt)
    assert out.startswith("[MOCK MODE]")
    m = parse_manifest([out])
    assert set(m.files) == {"go.mod", "hello.go", "hello_test.go"} and not m.rejected
    assert "\treturn" in m.files["hello.go"] and "undefined" not in out
    assert "exclamation" not in m.files["hello.go"]


def test_mock_fail_first_breaks_only_the_first_manifest(monkeypatch):
    monkeypatch.setenv("MOCK_RUN_FAIL_FIRST", "1")
    sys_prompt = f"base\n\n{file_manifest_marker('go')}"
    client = swe_agent().llm_client
    first = parse_manifest([client.call("Implement the following task by writing code.", sys_prompt)])
    assert "exclamation" in first.files["hello.go"]
    second = parse_manifest([client.call("This is a REWORK.\nRework attempt: 2", sys_prompt)])
    assert "exclamation" not in second.files["hello.go"]


def test_non_make_roles_ignore_the_marker():
    qa = qa_agent().llm_client
    out = qa.call("x", f"base\n\n{file_manifest_marker('go')}")
    assert "Result: PASS" in out and "path=" not in out


def test_unknown_template_marker_falls_back():
    out = swe_agent().llm_client.call("x", "base\n\n" + file_manifest_marker("cobol"))
    assert "```python" in out


# ---- QA sees the report; SWE sees the failing report ----


def test_qa_prompt_contains_the_execution_report(tmp_path):
    lineup = Lineup("main", (PM, SWE, RUN, QA))
    swe_client = ScriptedClient("Software Engineer", "SWE_agent",
                                ["```go path=main.go\npackage main\n```\n```go path=go.mod\nmodule x\n```\n"])
    qa_client = ScriptedClient("Quality Assurance", "QA_agent")
    project = make_project(tmp_path, [make_task()])
    orch, events = make_orchestrator(project, engine="langgraph", swe_client=swe_client, qa_client=qa_client)
    orch._agents["runner"] = RunAgent("runner", templates.get_template("go").model_copy(update={"enabled": True}),
                                      FakeRunner(fail_first=False, step_delay_ms=0), projects_dir=project)
    orch._graph_runner.use_lineup(lineup)
    t = asyncio.run(orch.process_task(make_task()))
    assert t.status.value == "done"
    prompt = qa_client.prompts[0]
    assert "execution_report:" in prompt and "# 執行報告" in prompt and "go test ./..." in prompt
    assert "runner_output" not in prompt  # not duplicated
