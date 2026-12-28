"""``AnthropicClient.stream`` with a fake SDK, no network (live-action-hud plan D15; Task 29).

Read from anthropic 2.8.0 (``lib/streaming/_messages.py``, ``_beta_messages.py``, ``_streaming.py``):
``text_stream`` keeps only ``text_delta`` (thinking never reaches it); a server-side fallback arrives
mid-stream as a ``content_block_start`` of type ``fallback`` after the declined model's partial
output, which is to be discarded (refusals-and-fallback guide); an ``error`` event mid-stream is
raised as the client's status error (the stream's HTTP status is 200). So: the same request as
``call``, only text pieces, ``STREAM_RESET`` at a fallback, and ``call``'s checks on the final message.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.llm_client import (
    STREAM_RESET,
    AnthropicClient,
    LLMRefusalError,
    LLMTruncatedError,
    LLMUnexpectedStopError,
    LLMUsage,
    MockLLMClient,
)
from tests.test_anthropic_client import FAKE_KEY, message, text, thinking, usage


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)


# -- fakes ------------------------------------------------------------------------


def start(block_type: str):
    return SimpleNamespace(type="content_block_start", index=0, content_block=SimpleNamespace(type=block_type))


def delta(value: str, kind: str = "text_delta"):
    d = SimpleNamespace(type=kind, text=value) if kind == "text_delta" else SimpleNamespace(type=kind, thinking=value)
    return SimpleNamespace(type="content_block_delta", index=0, delta=d)


def other(kind: str):
    return SimpleNamespace(type=kind)


class FakeStream:
    """What ``messages.stream(...)`` returns: a context manager yielding events, then the message."""

    def __init__(self, events, final, fail_after=None, error=None):
        self.events, self.final, self.fail_after, self.error = events, final, fail_after, error
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def __iter__(self):
        for i, event in enumerate(self.events):
            if self.fail_after is not None and i == self.fail_after:
                raise self.error
            yield event

    def get_final_message(self):
        return self.final


class FakeSDK:
    def __init__(self, stream: FakeStream | Exception):
        self.stream_result = stream
        self.calls: list[tuple[str, dict]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._beta))
        self.messages = SimpleNamespace(stream=self._plain)

    def _answer(self):
        if isinstance(self.stream_result, Exception):
            raise self.stream_result
        return self.stream_result

    def _beta(self, **kwargs):
        self.calls.append(("beta", kwargs))
        return self._answer()

    def _plain(self, **kwargs):
        self.calls.append(("plain", kwargs))
        return self._answer()


def client_for(stream, model="claude-opus-5-5"):
    sdk = FakeSDK(stream)
    return AnthropicClient(model=model, api_key_env="ANTHROPIC_API_KEY", sdk_client=sdk), sdk


class StatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


# -- the request --------------------------------------------------------------------


@pytest.mark.parametrize(("model", "endpoint"), [
    ("claude-opus-5-5", "beta"), ("claude-sonnet-5-5", "beta"), ("claude-fable-5-2", "beta"), ("claude-haiku-5-5", "plain"),
])
def test_the_same_request_as_call_key_by_key(model, endpoint):
    client, sdk = client_for(FakeStream([delta("hi")], message([text("hi")])), model)
    list(client.stream("the prompt", "the system"))
    (used, kwargs), = sdk.calls
    assert used == endpoint
    assert kwargs == client._build_request("the prompt", "the system")
    if endpoint == "beta":
        assert kwargs["fallbacks"] == "default" and kwargs["betas"] == ["server-side-fallback-2026-07-01"]
        assert kwargs["output_config"] == {"effort": "medium"}
    assert not {"thinking", "temperature", "top_p", "top_k", "budget_tokens", "stream"} & set(kwargs)


# -- pieces, usage ------------------------------------------------------------------


def test_only_text_pieces_are_yielded_and_usage_is_set_at_the_end():
    events = [other("message_start"), start("thinking"), delta("hmm", "thinking_delta"), other("content_block_stop"),
              start("text"), delta("Hello"), delta(", world"), other("content_block_stop"), other("message_delta"),
              other("message_stop")]
    final = message([thinking("hmm"), text("Hello, world")], usage_=usage(100, 20, cache_creation=5, cache_read=7))
    client, _ = client_for(FakeStream(events, final))
    pieces = client.stream("p")
    assert next(pieces) == "Hello"
    assert client.last_usage is None  # not until the stream has ended
    assert list(pieces) == [", world"]
    assert client.last_usage == LLMUsage(112, 20)


def test_a_fallback_mid_stream_resets_and_only_the_fallback_answer_counts():
    events = [start("text"), delta("I can "), delta("partly"), other("content_block_stop"),
              start("fallback"), other("content_block_stop"),
              start("text"), delta("The full "), delta("answer."), other("content_block_stop")]
    final = message([text("I can partly"), SimpleNamespace(type="fallback"), text("The full answer.")])
    client, _ = client_for(FakeStream(events, final))
    pieces = list(client.stream("p"))
    assert pieces == ["I can ", "partly", STREAM_RESET, "The full ", "answer."]
    after = pieces[len(pieces) - pieces[::-1].index(STREAM_RESET):]
    assert "".join(after) == client._text_after_fallback(final) == "The full answer."


def test_a_fallback_before_any_output_is_a_reset_with_nothing_to_drop():
    final = message([SimpleNamespace(type="fallback"), text("answer")])
    client, _ = client_for(FakeStream([start("fallback"), start("text"), delta("answer")], final))
    assert list(client.stream("p")) == [STREAM_RESET, "answer"]


def test_the_mock_never_resets():
    assert STREAM_RESET not in list(MockLLMClient(role="Software Engineer", name="SWE_agent").stream("p"))


# -- stop reasons after partial output ----------------------------------------------


@pytest.mark.parametrize(("stop_reason", "error"), [("refusal", LLMRefusalError), ("max_tokens", LLMTruncatedError),
                                                     ("pause_turn", LLMUnexpectedStopError)])
def test_a_bad_stop_reason_is_raised_after_the_pieces_already_sent(stop_reason, error):
    final = message([text("half an ans")], stop_reason=stop_reason, usage_=usage(30, 9),
                    stop_details=SimpleNamespace(category="cyber"))
    client, _ = client_for(FakeStream([delta("half "), delta("an ans")], final))
    got: list = []
    with pytest.raises(error) as raised:
        for piece in client.stream("p"):
            got.append(piece)
    assert got == ["half ", "an ans"]
    assert client.last_usage == LLMUsage(30, 9)  # billed even so, recorded first
    assert getattr(raised.value, "retryable", True) is False
    if stop_reason == "refusal":
        assert "cyber" in str(raised.value)


def test_no_text_at_all_is_an_error():
    client, _ = client_for(FakeStream([start("thinking"), delta("x", "thinking_delta")], message([thinking("x")])))
    with pytest.raises(LLMUnexpectedStopError):
        list(client.stream("p"))


def test_text_only_before_the_fallback_is_no_answer():
    final = message([text("declined part"), SimpleNamespace(type="fallback")])
    client, _ = client_for(FakeStream([delta("declined part"), start("fallback")], final))
    with pytest.raises(LLMUnexpectedStopError):
        list(client.stream("p"))


# -- failures -----------------------------------------------------------------------


def test_an_error_event_mid_stream_is_raised_as_is_and_stays_retryable():
    error = StatusError(200)  # the SDK's status error for an `error` event (overloaded) on a 200 stream
    stream = FakeStream([delta("some "), delta("text")], message(), fail_after=1, error=error)
    client, _ = client_for(stream)
    got: list = []
    with pytest.raises(StatusError) as raised:
        for piece in client.stream("p"):
            got.append(piece)
    assert got == ["some "] and raised.value is error
    assert getattr(error, "retryable", True) is True
    assert stream.closed and client.last_usage is None


def test_a_permanent_4xx_when_opening_is_not_retried():
    error = StatusError(400)
    client, _ = client_for(error)
    with pytest.raises(StatusError):
        next(client.stream("p"))
    assert error.retryable is False


def test_stopping_early_closes_the_stream():
    stream = FakeStream([delta("a"), delta("b"), delta("c")], message([text("abc")]))
    client, _ = client_for(stream)
    pieces = client.stream("p")
    assert next(pieces) == "a"
    pieces.close()
    assert stream.closed
