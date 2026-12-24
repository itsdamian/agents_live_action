"""The token pump and ``agent:token`` (live-action-hud plan D16; Task 31).

The pump (``core/token_pump.py``) throttles what an agent's sink hears into events: 500 ms / 160
characters, at most 40 per execution with ``final`` exactly once (and ``truncated`` past the cap),
``seq`` strictly increasing, a new attempt or a reset clears what the HUD shows. End to end, with a
live listener and ``stream_tokens`` on: the events reach the live channel only, the texts joined are
the agent's output, and the ordinary channel (``on_event``) is exactly as without streaming. Mock and
a fake Anthropic SDK (no network).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import config
from agents.base_agent import TOKEN_ATTEMPT, TOKEN_RESET, TOKEN_TEXT
from agents.pm_agent import PMAgent
from agents.qa_agent import QAAgent
from agents.swe_agent import SWEAgent
from core.llm_client import AnthropicClient, MockLLMClient
from core.pipeline import PipelineOrchestrator
from core.token_pump import MAX_EVENTS, THROTTLE_CHARS, THROTTLE_S, TokenPump
from tests.pipeline_harness import _make_config, make_project, make_task, signatures
from tests.test_anthropic_client import FAKE_KEY, message, text, usage
from tests.test_anthropic_stream import FakeSDK, FakeStream, delta, start

GRAPH_ONLY = pytest.mark.skipif(config.get_pipeline_engine() != "langgraph", reason="agent:token needs the graph engine")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    for name in ("MOCK_STEP_DELAY_MS", "MOCK_STREAM_CHUNK_DELAY_MS", "MOCK_CHECK_FAIL_FIRST", "LIVE_TOKENS"):
        monkeypatch.delenv(name, raising=False)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def pump_with_clock():
    clock = Clock()
    return TokenPump("t1", "swe", clock=clock), clock


def joined_after_last_clear(events: list[dict]) -> str:
    """What the HUD shows at the end: texts after the last reset (or attempt change)."""

    shown, attempt = "", None
    for e in events:
        if e["reset"] or e["attempt"] != attempt:
            shown, attempt = "", e["attempt"]
        shown += e["text"]
    return shown


# -- the pump ----------------------------------------------------------------------------


def test_160_waiting_characters_go_out_at_once_and_fewer_wait_for_500_ms():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    pump.sink(TOKEN_TEXT, "x" * THROTTLE_CHARS)
    assert [e["text"] for e in pump.drain()] == ["x" * THROTTLE_CHARS]
    pump.sink(TOKEN_TEXT, "short")
    clock.now = 0.45
    assert pump.drain() == []
    clock.now = 0.51
    (event,) = pump.drain()
    assert event == {"task_id": "t1", "station": "swe", "attempt": 1, "seq": 2, "text": "short",
                     "final": False, "truncated": False, "reset": False}


def test_one_final_event_with_what_is_left_then_nothing_more():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    pump.sink(TOKEN_TEXT, "tail")
    (final,) = pump.drain(final=True)
    assert (final["text"], final["final"], final["truncated"], final["seq"]) == ("tail", True, False, 1)
    pump.sink(TOKEN_TEXT, "late")
    assert pump.drain() == [] and pump.drain(final=True) == []


def test_at_most_40_events_the_last_final_and_truncated():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    events = []
    for i in range(100):
        pump.sink(TOKEN_TEXT, "y" * THROTTLE_CHARS)
        clock.now += 0.6
        events += pump.drain()
    events += pump.drain(final=True)
    assert len(events) == MAX_EVENTS
    assert [e["seq"] for e in events] == list(range(1, MAX_EVENTS + 1))
    assert [e["final"] for e in events].count(True) == 1 and events[-1]["final"]
    assert events[-1]["truncated"] is True and events[-1]["text"] == ""
    assert not any(e["truncated"] for e in events[:-1])


def test_a_new_attempt_drops_the_failed_attempts_unsent_text():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    pump.sink(TOKEN_TEXT, "half of a fail")
    pump.sink(TOKEN_ATTEMPT, 2)
    pump.sink(TOKEN_TEXT, "the answer")
    (final,) = pump.drain(final=True)
    assert (final["attempt"], final["text"]) == (2, "the answer")


def test_a_reset_goes_out_at_once_and_only_what_follows_counts():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    pump.sink(TOKEN_TEXT, "x" * THROTTLE_CHARS)
    events = pump.drain()
    pump.sink(TOKEN_TEXT, "declined tail")
    pump.sink(TOKEN_RESET, None)
    pump.sink(TOKEN_TEXT, "fallback answer")
    events += pump.drain()
    events += pump.drain(final=True)
    assert [(e["reset"], e["text"]) for e in events] == [(False, "x" * THROTTLE_CHARS), (True, ""), (False, "fallback answer")]
    assert joined_after_last_clear(events) == "fallback answer"


def test_the_throttle_is_500_ms():
    assert THROTTLE_S == 0.5  # QA gate E F3: 40 events last ~20 s of a real answer, not ~4 s


def test_a_reset_past_the_cap_rides_on_the_final_event():
    """QA gate E F4: with no slot left the reset is not lost; the HUD still clears the declined text."""

    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    events = []
    for _ in range(MAX_EVENTS - 1):
        pump.sink(TOKEN_TEXT, "d" * THROTTLE_CHARS)
        events += pump.drain()
    assert len(events) == MAX_EVENTS - 1  # only the final slot left
    pump.sink(TOKEN_RESET, None)
    pump.sink(TOKEN_TEXT, "fallback answer")
    events += pump.drain()
    events += pump.drain(final=True)
    assert len(events) == MAX_EVENTS
    final = events[-1]
    assert (final["final"], final["reset"], final["truncated"], final["text"]) == (True, True, True, "")
    assert joined_after_last_clear(events) == ""  # nothing of the declined model is left shown


def test_a_new_attempt_after_a_reset_past_the_cap_does_not_reset_the_final():
    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    for _ in range(MAX_EVENTS - 1):
        pump.sink(TOKEN_TEXT, "d" * THROTTLE_CHARS)
        pump.drain()
    pump.sink(TOKEN_RESET, None)
    pump.sink(TOKEN_ATTEMPT, 2)
    pump.sink(TOKEN_TEXT, "retry")
    (final,) = pump.drain(final=True)
    assert (final["attempt"], final["reset"], final["truncated"], final["text"]) == (2, False, False, "retry")


def test_an_agent_that_never_reached_its_llm_sends_nothing():
    pump, _ = pump_with_clock()
    assert pump.drain(final=True) == []


def test_the_sink_is_safe_to_call_from_another_thread():
    import threading

    pump, clock = pump_with_clock()
    pump.sink(TOKEN_ATTEMPT, 1)
    threads = [threading.Thread(target=lambda: [pump.sink(TOKEN_TEXT, "a") for _ in range(500)]) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (final,) = pump.drain(final=True)
    assert final["text"] == "a" * 2000


# -- end to end --------------------------------------------------------------------------


def long_answer(n=120):
    return "".join(f"第{i}行：實作登入頁的一部分。\n" for i in range(n))


def anthropic_swe(answer: str):
    pieces = [answer[i:i + 7] for i in range(0, len(answer), 7)]
    final = message([text(answer)], usage_=usage(400, 300))
    sdk = FakeSDK(FakeStream([start("text"), *[delta(p) for p in pieces]], final))
    return AnthropicClient(model="claude-haiku-5-5", api_key_env="ANTHROPIC_API_KEY", sdk_client=sdk), sdk


def run(tmp_path, *, stream_tokens: bool, swe_client=None, slow_chunks_ms: int = 0, monkeypatch=None):
    if slow_chunks_ms and monkeypatch is not None:
        monkeypatch.setenv("MOCK_STREAM_CHUNK_DELAY_MS", str(slow_chunks_ms))
    task = make_task()
    project = make_project(tmp_path, [task])
    events: list[tuple[str, dict]] = []
    live: list[tuple[str, dict]] = []
    pm = PMAgent(_make_config("PM_agent", "Project Manager"),
                 llm_client=MockLLMClient(role="Project Manager", name="PM_agent"), retry_wait_multiplier=0)
    swe = SWEAgent(_make_config("SWE_agent", "Software Engineer"),
                   llm_client=swe_client or MockLLMClient(role="Software Engineer", name="SWE_agent"), retry_wait_multiplier=0)
    qa = QAAgent(_make_config("QA_agent", "Quality Assurance"),
                 llm_client=MockLLMClient(role="Quality Assurance", name="QA_agent"), retry_wait_multiplier=0)
    orch = PipelineOrchestrator(
        project.name, project, pm, swe, qa,
        on_event=lambda e, d: events.append((e, d)),
        on_live_event=lambda e, d: live.append((e, d)),
        write_status=True, write_deliverables=False, engine="langgraph", stream_tokens=stream_tokens,
    )
    asyncio.run(orch.process_task(task))
    return task, events, live


def tokens_of(live, station):
    return [d for e, d in live if e == "agent:token" and d["station"] == station]


@GRAPH_ONLY
def test_mock_every_seat_streams_its_output_and_on_event_is_unchanged(tmp_path, monkeypatch):
    (tmp_path / "streamed").mkdir()
    (tmp_path / "plain").mkdir()
    task, events, live = run(tmp_path / "streamed", stream_tokens=True)
    _, plain_events, plain_live = run(tmp_path / "plain", stream_tokens=False)

    assert signatures(events) == signatures(plain_events)  # the ordinary channel, unchanged (AC13)
    assert not any(e == "agent:token" for e, _ in events)
    assert not any(e == "agent:token" for e, _ in plain_live)
    for station, output in (("pm", task.pm_output), ("swe", task.swe_output), ("qa", task.qa_output)):
        tokens = tokens_of(live, station)
        assert 1 <= len(tokens) <= MAX_EVENTS
        assert [t["seq"] for t in tokens] == list(range(1, len(tokens) + 1))
        assert [t["final"] for t in tokens].count(True) == 1 and tokens[-1]["final"]
        assert {t["attempt"] for t in tokens} == {1}
        assert joined_after_last_clear(tokens) == output


@GRAPH_ONLY
def test_tokens_come_between_the_thinking_phase_and_the_output_phase(tmp_path):
    _, _, live = run(tmp_path, stream_tokens=True)
    swe = [(e, d.get("phase")) for e, d in live if d.get("station") == "swe"]
    phases = [p for e, p in swe if e == "agent:phase"]
    assert phases == ["intake", "thinking", "output"]
    kinds = [e if e == "agent:token" else p for e, p in swe]
    first, last = kinds.index("agent:token"), len(kinds) - 1 - kinds[::-1].index("agent:token")
    assert kinds.index("thinking") < first and last < kinds.index("output")


@GRAPH_ONLY
def test_a_slow_long_mock_answer_is_throttled_and_capped(tmp_path, monkeypatch):
    class LongSWE(MockLLMClient):
        def call(self, prompt, system_prompt=None):
            super().call(prompt, system_prompt)  # usage, as a Mock would
            return long_answer()

    task, _, live = run(tmp_path, stream_tokens=True, swe_client=LongSWE(role="Software Engineer", name="SWE_agent"),
                        slow_chunks_ms=1, monkeypatch=monkeypatch)
    tokens = tokens_of(live, "swe")
    assert len(tokens) <= MAX_EVENTS
    assert tokens[-1]["final"] and [t["seq"] for t in tokens] == list(range(1, len(tokens) + 1))
    if not tokens[-1]["truncated"]:
        assert joined_after_last_clear(tokens) == task.swe_output == long_answer()
    assert len(tokens) > 1  # really throttled into several events, not one


@GRAPH_ONLY
def test_a_fake_anthropic_swe_streams_and_its_usage_and_output_match_a_plain_call(tmp_path):
    client, sdk = anthropic_swe(long_answer(30))
    task, events, live = run(tmp_path, stream_tokens=True, swe_client=client)
    assert [endpoint for endpoint, _ in sdk.calls] == ["plain"]  # messages.stream (haiku: no beta)
    tokens = tokens_of(live, "swe")
    assert 1 <= len(tokens) <= MAX_EVENTS and tokens[-1]["final"]
    assert joined_after_last_clear(tokens) == task.swe_output == long_answer(30)
    swe_done = [d for e, d in events if e == "station:update" and d.get("station") == "swe" and d.get("status") == "done"]
    assert len(swe_done) == 1


@GRAPH_ONLY
def test_a_fallback_mid_stream_sends_a_reset_and_the_rest_is_the_output(tmp_path):
    answer = "The full answer, from the fallback model."
    final = message([text("I can partly"), SimpleNamespace(type="fallback"), text(answer)])
    sdk = FakeSDK(FakeStream([start("text"), delta("I can "), delta("partly"), start("fallback"), start("text"),
                              delta("The full answer, "), delta("from the fallback model.")], final))
    client = AnthropicClient(model="claude-haiku-5-5", api_key_env="ANTHROPIC_API_KEY", sdk_client=sdk)
    task, _, live = run(tmp_path, stream_tokens=True, swe_client=client)
    tokens = tokens_of(live, "swe")
    assert any(t["reset"] for t in tokens)
    assert joined_after_last_clear(tokens) == task.swe_output == answer


@GRAPH_ONLY
def test_without_stream_tokens_a_live_listener_hears_phases_only_and_no_stream_is_used(tmp_path):
    class NoStream(MockLLMClient):
        def stream(self, prompt, system_prompt=None):
            raise AssertionError("stream must not be used when tokens are off")

    _, _, live = run(tmp_path, stream_tokens=False, swe_client=NoStream(role="Software Engineer", name="SWE_agent"))
    assert {e for e, _ in live} == {"agent:phase"}


def test_live_tokens_is_off_unless_set(monkeypatch):
    assert config.is_live_tokens() is False
    for value, expected in (("true", True), ("1", True), ("yes", True), ("false", False), ("", False)):
        monkeypatch.setenv("LIVE_TOKENS", value)
        assert config.is_live_tokens() is expected
