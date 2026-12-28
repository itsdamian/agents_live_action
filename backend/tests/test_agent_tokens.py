"""``BaseAgent.run(..., on_token=...)`` and ``_run_station(..., on_token=...)`` (plan D15; Task 30).

With a sink every LLM attempt goes through ``llm_client.stream``: the sink hears the attempt number
first, then every piece, and a reset when the stream says to drop what it sent (a server-side
fallback). The answer is the pieces after the last reset, so the result is the same with or without
a sink. Without one the call path is exactly as before.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agents.base_agent import TOKEN_ATTEMPT, TOKEN_RESET, TOKEN_TEXT, AgentResult, BaseAgent
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.swe_agent import SWEAgent
from core.llm_client import STREAM_RESET, LLMUsage, MockLLMClient
from tests.pipeline_harness import ScriptedClient, _make_config, make_orchestrator, make_project, make_task


@pytest.fixture(autouse=True)
def _no_delays(monkeypatch):
    for name in ("MOCK_STEP_DELAY_MS", "MOCK_STREAM_CHUNK_DELAY_MS", "MOCK_CHECK_FAIL_FIRST"):
        monkeypatch.delenv(name, raising=False)


def same(a: AgentResult, b: AgentResult) -> bool:
    ignore = {"execution_time", "log_path"}
    return {k: v for k, v in vars(a).items() if k not in ignore} == {k: v for k, v in vars(b).items() if k not in ignore}


def agents():
    return {
        "pm": lambda: PMAgent(_make_config("PM_agent", "Project Manager"),
                              llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0),
        "swe": lambda: SWEAgent(_make_config("SWE_agent", "Software Engineer"),
                                llm_client=MockLLMClient(role="Software Engineer", name="SWE_agent"), retry_wait_multiplier=0),
        "qa": lambda: QAAgent(_make_config("QA_agent", "Quality Assurance"),
                              llm_client=MockLLMClient(role="Quality Assurance", name="QA_agent"), retry_wait_multiplier=0),
    }


@pytest.mark.parametrize("station", ["pm", "swe", "qa"])
def test_the_result_is_the_same_with_or_without_a_sink(tmp_path, station):
    make = agents()
    context = {"pm_output": "規格", "swe_output": "程式"}
    plain = make[station]().run(make_task(), context, tmp_path)
    heard: list[tuple[str, object]] = []
    streamed = make[station]().run(make_task(), context, tmp_path, on_token=lambda k, v: heard.append((k, v)))

    assert plain.success and same(plain, streamed)
    assert heard[0] == (TOKEN_ATTEMPT, 1)
    assert "".join(v for k, v in heard if k == TOKEN_TEXT) == streamed.output
    assert len([k for k, _ in heard if k == TOKEN_TEXT]) > 1  # really streamed, in pieces


def test_a_failed_first_attempt_is_retried_and_the_sink_hears_attempt_1_then_2(tmp_path):
    config = _make_config("SWE_agent", "Software Engineer").model_copy(update={"max_retries": 2})
    client = ScriptedClient("Software Engineer", "SWE_agent", [RuntimeError("overloaded"), None])
    agent = SWEAgent(config, llm_client=client, retry_wait_multiplier=0)
    heard: list[tuple[str, object]] = []
    result = agent.run(make_task(), {"pm_output": "規格"}, tmp_path, on_token=lambda k, v: heard.append((k, v)))

    assert result.success
    assert [v for k, v in heard if k == TOKEN_ATTEMPT] == [1, 2]
    second = heard.index((TOKEN_ATTEMPT, 2))
    assert [k for k, _ in heard[:second]] == [TOKEN_ATTEMPT]  # the first attempt failed before any piece
    assert "".join(v for k, v in heard[second:] if k == TOKEN_TEXT) == result.output


class Echo(BaseAgent):
    def process(self, task, context=None):
        return self.call_llm(task.title)


class FallbackClient(MockLLMClient):
    """Streams a declined start, a reset, then the answer; ``call`` gives only the answer."""

    def call(self, prompt, system_prompt=None):
        self.last_usage = LLMUsage(10, 4)
        return "good answer"

    def stream(self, prompt, system_prompt=None):
        yield "I can "
        yield "par"
        yield STREAM_RESET
        yield "good "
        yield "answer"
        self.last_usage = LLMUsage(10, 4)


def test_a_reset_drops_what_was_streamed_and_the_answer_is_what_follows(tmp_path):
    heard: list[tuple[str, object]] = []
    agent = Echo(_make_config("Echo", "Echo"), llm_client=FallbackClient(), retry_wait_multiplier=0)
    result = agent.run(make_task(), None, tmp_path, on_token=lambda k, v: heard.append((k, v)))
    plain = Echo(_make_config("Echo", "Echo"), llm_client=FallbackClient(), retry_wait_multiplier=0).run(make_task(), None, tmp_path)

    assert result.output == "good answer" and same(result, plain)
    assert heard == [(TOKEN_ATTEMPT, 1), (TOKEN_TEXT, "I can "), (TOKEN_TEXT, "par"), (TOKEN_RESET, None),
                     (TOKEN_TEXT, "good "), (TOKEN_TEXT, "answer")]
    assert (result.input_tokens, result.output_tokens) == (10, 4)


def test_a_sink_that_raises_never_decides_the_outcome(tmp_path):
    def broken(kind, value):
        raise ValueError("the HUD is gone")

    make = agents()
    result = make["pm"]().run(make_task(), None, tmp_path, on_token=broken)
    assert result.success and result.output


def test_without_a_sink_stream_is_never_used_and_the_sink_ends_with_the_run(tmp_path):
    class NoStream(MockLLMClient):
        def stream(self, prompt, system_prompt=None):
            raise AssertionError("stream must not be used without a sink")

    agent = Echo(_make_config("Echo", "Echo"), llm_client=NoStream(), retry_wait_multiplier=0)
    assert agent.run(make_task(), None, tmp_path).success
    # A run with a sink, then one without: the second does not stream to the first's sink.
    agent.llm_client = MockLLMClient()
    agent.run(make_task(), None, tmp_path, on_token=lambda k, v: None)
    agent.llm_client = NoStream()
    assert agent.run(make_task(), None, tmp_path).success
    assert agent._token_sink is None


def test_the_sink_is_cleared_as_soon_as_a_run_ends(tmp_path):
    """QA gate E F5: the sink must not outlive its run (the HUD listener could be gone)."""

    make = agents()
    agent = make["swe"]()
    assert agent.run(make_task(), {"pm_output": "規格"}, tmp_path, on_token=lambda k, v: None).success
    assert agent._token_sink is None

    class Boom(MockLLMClient):
        def call(self, prompt, system_prompt=None):
            raise RuntimeError("down")

    failing = Echo(_make_config("Echo", "Echo").model_copy(update={"max_retries": 1}), llm_client=Boom(),
                   retry_wait_multiplier=0)
    assert not failing.run(make_task(), None, tmp_path, on_token=lambda k, v: None).success
    assert failing._token_sink is None


# -- the station runner ---------------------------------------------------------------


class ThreeArgAgent:
    """A test double with the old ``run`` signature (no ``on_token``)."""

    name = "PM_agent"

    def __init__(self):
        self.calls = []

    def run(self, task, context, project_path):
        self.calls.append((task.id, context, project_path))
        return AgentResult(agent_name=self.name, task_id=task.id, success=True, output="ok", error=None,
                           execution_time=0.0, log_path=None)


def test_run_station_passes_on_token_only_when_given(tmp_path: Path):
    project = make_project(tmp_path, [make_task()])
    orch, _ = make_orchestrator(project)
    old = ThreeArgAgent()
    orch._agents["pm"] = old
    result = asyncio.run(orch._run_station("pm", make_task(), None))
    assert result.success and len(old.calls) == 1  # called exactly as before

    heard: list[tuple[str, object]] = []
    orch._agents["pm"] = PMAgent(_make_config("PM_agent", "Project Manager"),
                                 llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0)
    result = asyncio.run(orch._run_station("pm", make_task(), None, on_token=lambda k, v: heard.append((k, v))))
    assert result.success and heard[0] == (TOKEN_ATTEMPT, 1)
    assert "".join(v for k, v in heard if k == TOKEN_TEXT) == result.output


def test_an_execution_seat_accepts_a_sink_and_ignores_it():
    import inspect

    from agents.run_agent import RunAgent

    assert "on_token" in inspect.signature(RunAgent.run).parameters
