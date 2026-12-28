"""``LLMClient.stream`` and ``MockLLMClient.stream`` (live-action-hud plan D15; Task 28).

Joined, the pieces are exactly what ``call`` returns and ``last_usage`` is the same. The Mock goes
through ``self.call`` and cuts its answer into 8-character pieces, so a test client that overrides
``call`` streams its own script. ``MOCK_STREAM_CHUNK_DELAY_MS`` waits between pieces only.
"""

from __future__ import annotations

import logging

import pytest

import config
from core import llm_client
from core.llm_client import LLMClient, LLMUsage, MockLLMClient
from tests.pipeline_harness import ScriptedClient

ROLES = [
    {"role": "Project Manager", "name": "PM_agent"},
    {"role": "Software Engineer", "name": "SWE_agent"},
    {"role": "Quality Assurance", "name": "QA_agent"},
    {"role": "", "name": "designer", "role_key": "make"},
    {"role": "", "name": "security", "role_key": "check"},
]
PROMPT = "Task: 加登入頁\n為登入功能撰寫規格與測試。"
SYSTEM = "你是團隊的一員。"


@pytest.fixture(autouse=True)
def _no_delays(monkeypatch):
    monkeypatch.delenv("MOCK_STEP_DELAY_MS", raising=False)
    monkeypatch.delenv("MOCK_STREAM_CHUNK_DELAY_MS", raising=False)
    monkeypatch.delenv("MOCK_CHECK_FAIL_FIRST", raising=False)


@pytest.mark.parametrize("who", ROLES, ids=[r["name"] for r in ROLES])
def test_the_pieces_join_to_the_call_answer_with_the_same_usage(who):
    called, streamed = MockLLMClient(**who), MockLLMClient(**who)
    answer = called.call(PROMPT, SYSTEM)
    pieces = list(streamed.stream(PROMPT, SYSTEM))

    assert "".join(pieces) == answer
    assert streamed.last_usage == called.last_usage and isinstance(streamed.last_usage, LLMUsage)
    assert len(pieces) > 1
    assert all(len(p) == 8 for p in pieces[:-1]) and 1 <= len(pieces[-1]) <= 8


def test_a_client_that_overrides_call_streams_its_own_answer():
    client = ScriptedClient("Software Engineer", "SWE_agent", ["自訂的回答，比八個字長一點點。"])
    assert "".join(client.stream(PROMPT, SYSTEM)) == "自訂的回答，比八個字長一點點。"
    assert client.prompts == [PROMPT]  # one call, through the override


def test_an_error_from_call_comes_out_of_the_stream_before_any_piece():
    client = ScriptedClient("Software Engineer", "SWE_agent", [RuntimeError("boom")])
    with pytest.raises(RuntimeError, match="boom"):
        next(client.stream(PROMPT))


def test_the_base_class_streams_the_whole_answer_as_one_piece():
    class Plain(LLMClient):
        provider = "plain"

        def call(self, prompt, system_prompt=None):
            self.last_usage = LLMUsage(3, 4)
            return f"echo: {prompt}"

    client = Plain("plain-model")
    assert list(client.stream("hi")) == ["echo: hi"]
    assert client.last_usage == LLMUsage(3, 4)


def test_the_chunk_delay_waits_between_pieces_only(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(llm_client.time, "sleep", sleeps.append)
    monkeypatch.setenv("MOCK_STREAM_CHUNK_DELAY_MS", "20")
    pieces = list(MockLLMClient(role="Project Manager", name="PM_agent").stream(PROMPT))
    assert sleeps == [0.02] * (len(pieces) - 1)


def test_the_step_delay_still_applies_once_and_no_chunk_delay_by_default(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(llm_client.time, "sleep", sleeps.append)
    monkeypatch.setenv("MOCK_STEP_DELAY_MS", "1500")
    list(MockLLMClient(role="Project Manager", name="PM_agent").stream(PROMPT))
    assert sleeps == [1.5]  # the call's own pacing; nothing between pieces


@pytest.mark.parametrize("raw", ["-5", "fast", "1.5"])
def test_a_bad_chunk_delay_counts_as_zero_with_one_warning(monkeypatch, caplog, raw):
    config._warned_mock_stream_chunk_delay.clear()
    monkeypatch.setenv("MOCK_STREAM_CHUNK_DELAY_MS", raw)
    with caplog.at_level(logging.WARNING, logger="config"):
        assert config.get_mock_stream_chunk_delay_ms() == 0
        assert config.get_mock_stream_chunk_delay_ms() == 0
    assert [r.getMessage() for r in caplog.records] == [f"MOCK_STREAM_CHUNK_DELAY_MS={raw!r} is not a non-negative integer; using 0."]
