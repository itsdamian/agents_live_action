"""A real LLM answers in the language of the task; English tasks and the Mock keep their prompts."""

import pytest

from agents.base_agent import ANSWER_LANGUAGE_NOTE
from agents.custom_agent import CustomAgent, custom_agent_config
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.swe_agent import SWEAgent
from core.llm_client import ANTHROPIC_MODELS, AnthropicClient
from tests.test_no_execution_note import SECURITY, FakeSDK, RecordingMock, _anthropic, _config, _task, fake_key  # noqa: F401


def task(title="Add a handler", description="Write it."):
    return _task().model_copy(update={"title": title, "description": description})


def system_of(agent_cls, a_task, tmp_path):
    sdk = FakeSDK()
    agent = agent_cls(_config("x", "Base."), llm_client=_anthropic(sdk), retry_wait_multiplier=0)
    assert agent.run(a_task, {}, tmp_path).success
    return sdk.calls[0]["system"]


@pytest.mark.parametrize("agent_cls", [PMAgent, SWEAgent, QAAgent])
@pytest.mark.parametrize("words", [{"title": "加一個處理器"}, {"description": "處理器を書く"}, {"title": "핸들러 추가"}])
def test_every_station_is_told_to_answer_in_the_tasks_language(fake_key, tmp_path, agent_cls, words):  # noqa: F811
    system = system_of(agent_cls, task(**words), tmp_path)
    assert system.startswith("Base.") and system.endswith(ANSWER_LANGUAGE_NOTE)
    assert "Result: PASS" in ANSWER_LANGUAGE_NOTE  # the verdict line the pipeline reads stays as it is


def test_an_english_task_keeps_the_prompt(fake_key, tmp_path):  # noqa: F811
    assert ANSWER_LANGUAGE_NOTE not in system_of(QAAgent, task(), tmp_path)


def test_one_agent_does_not_carry_the_language_to_its_next_task(fake_key, tmp_path):  # noqa: F811
    sdk = FakeSDK()
    agent = QAAgent(_config("QA_agent", ""), llm_client=_anthropic(sdk), retry_wait_multiplier=0)
    agent.run(task(title="中文"), {}, tmp_path)
    agent.run(task(), {}, tmp_path)
    assert [ANSWER_LANGUAGE_NOTE in c["system"] for c in sdk.calls] == [True, False]


def test_custom_agents_are_told_too(fake_key, tmp_path):  # noqa: F811
    sdk = FakeSDK()
    config = custom_agent_config(SECURITY, "Security reviewer", llm_provider="anthropic", llm_model="claude-sonnet-5-5")
    CustomAgent(SECURITY, config, llm_client=_anthropic(sdk), retry_wait_multiplier=0).run(task(title="中文"), {}, tmp_path)
    assert sdk.calls[0]["system"].endswith(ANSWER_LANGUAGE_NOTE)


def test_the_mock_prompt_is_unchanged(tmp_path):
    mock = RecordingMock()
    QAAgent(_config("QA_agent", "Base."), llm_client=mock, retry_wait_multiplier=0).run(task(title="中文"), {}, tmp_path)
    assert mock.last_system_prompt == "Base."


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6"])
def test_the_5_6_models_are_offered_with_effort_and_fallback(fake_key, model):  # noqa: F811
    assert model in ANTHROPIC_MODELS
    sdk = FakeSDK()
    AnthropicClient(model, "ANTHROPIC_API_KEY", sdk_client=sdk).call("hi")
    (request,) = sdk.calls
    assert request["output_config"] == {"effort": "medium"} and request["fallbacks"] == "default"
    assert not {"thinking", "temperature", "tool_choice"} & set(request)
