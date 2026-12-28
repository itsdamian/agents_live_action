"""LLM client abstraction layer.

Defines a provider-agnostic :class:`LLMClient` interface plus concrete
implementations:

    * :class:`MockLLMClient`  — returns role-specific, fixed-format fake output
      tagged with ``[MOCK MODE]`` so the PM -> SWE -> QA pipeline works
      end-to-end without any real API credentials.
    * :class:`AnthropicClient` — real Claude calls through the official
      ``anthropic`` SDK (non-streaming). The SDK is imported lazily in the
      constructor, so Mock mode and tests never load it.
    * :class:`OpenAIClient` — framework only; its API call is still a placeholder.

The :func:`get_llm_client` factory chooses an implementation from an
:class:`~models.agent.AgentConfig`: it returns a :class:`MockLLMClient` when the
config explicitly requests the ``mock`` provider or when the referenced API-key
env var is not set, and otherwise returns the matching real-provider client.

Requirements:
    4.3 (fall back to mock mode when the referenced env var is not set so the
         pipeline still produces simulated responses),
    4.4 (mock output is clearly marked with [MOCK MODE]),
    4.5 (validate at init whether the configured api_key_env is set and give a
         clear message when it is missing).
"""

from __future__ import annotations

import logging
import os
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace

from config import (
    _is_set,
    get_mock_step_delay_ms,
    get_mock_stream_chunk_delay_ms,
    is_force_mock,
    is_mock_check_fail_first,
    is_mock_run_fail_first,
)
from core.usage_tracker import estimate_tokens
from models.agent import AgentConfig

logger = logging.getLogger(__name__)

# Marker prepended to every mock response (Requirement 4.4). Kept as a module
# constant so tests and the frontend can reference the exact string.
MOCK_MODE_MARKER = "[MOCK MODE]"
# The section a custom agent's prompt has once its work was sent back (agents/custom_agent.py).
MOCK_REWORK_MARKER = "[退件意見]"
# Appears in a make/SWE system prompt when the lineup has a run seat (agents/base_agent.py).
FILE_MANIFEST_MARKER_PREFIX = "[[FILE_MANIFEST template="


@dataclass(frozen=True)
class LLMUsage:
    """Token usage for a single LLM call (task 16 cost tracking)."""

    input_tokens: int
    output_tokens: int


class MissingAPIKeyError(RuntimeError):
    """Raised when a real-provider client is constructed without its API key.

    Carries the offending env-var name so callers can surface a clear,
    actionable message (Requirement 4.5).
    """

    def __init__(self, provider: str, api_key_env: str) -> None:
        self.provider = provider
        self.api_key_env = api_key_env
        super().__init__(
            f"LLM provider '{provider}' requires the environment variable "
            f"'{api_key_env}' to be set, but it is missing or empty. "
            f"Set '{api_key_env}' or use the 'mock' provider."
        )


class LLMCallError(RuntimeError):
    """A provider call finished but its result must not be used as agent output.

    ``retryable = False`` tells BaseAgent's retry loop not to try again: the same
    request would only be refused/truncated again (and billed again).
    """

    retryable = False


class LLMRefusalError(LLMCallError):
    """The model refused the request (``stop_reason == "refusal"``). Not retried."""


class LLMTruncatedError(LLMCallError):
    """Output hit ``max_tokens`` and was cut off (``stop_reason == "max_tokens"``)."""


class LLMUnexpectedStopError(LLMCallError):
    """Unexpected ``stop_reason`` (or no text at all) in a response."""


class StreamReset:
    """Yielded by :meth:`LLMClient.stream` in place of text: drop every piece received so far.

    Claude's server-side fallback (live-action-hud Task 29): when the requested model declines
    partway through a streamed answer, its partial output has already been streamed, then a
    ``fallback`` block hands over to another model, which answers from the start. That partial
    output is incomplete and must be discarded (refusals-and-fallback guide), so the stream says
    so here. Only the pieces after the last reset make up the answer.
    """

    _instance: StreamReset | None = None

    def __new__(cls) -> StreamReset:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "STREAM_RESET"


STREAM_RESET = StreamReset()


class LLMClient(ABC):
    """Abstract base class for all LLM clients.

    A client wraps a single provider/model and exposes one operation,
    :meth:`call`, which sends a prompt (with an optional system prompt) and
    returns the model's text response. After each call, :attr:`last_usage`
    holds the token usage of that call (task 16 cost tracking), or ``None`` if
    the call did not report usage.
    """

    # Provider name used for cost lookup; overridden by concrete clients.
    provider: str = "unknown"

    def __init__(self, model: str) -> None:
        self.model = model
        self.last_usage: LLMUsage | None = None

    @abstractmethod
    def call(self, prompt: str, system_prompt: str | None = None) -> str:
        """Send ``prompt`` to the model and return its text response.

        Args:
            prompt: The user/task prompt to send.
            system_prompt: Optional system prompt establishing the agent's role
                and behavior.

        Returns:
            The model's text response.
        """
        raise NotImplementedError

    def stream(self, prompt: str, system_prompt: str | None = None) -> Iterator[str | StreamReset]:
        """Yield the response in pieces as the model produces it (plan D15).

        The pieces after the last :data:`STREAM_RESET` (all of them when there is none), joined,
        are the answer: what :meth:`call` would return. :attr:`last_usage` is set the same way
        once the stream has ended. A refusal or truncation found at the end is raised after the
        pieces already yielded. This default yields the whole :meth:`call` result as one piece; a
        client that can stream overrides it.
        """

        yield self.call(prompt, system_prompt)

    @property
    def is_mock(self) -> bool:
        """Whether this client produces simulated (mock) output."""

        return False


# ---------------------------------------------------------------------------
# Mock client
# ---------------------------------------------------------------------------


class MockLLMClient(LLMClient):
    """Return role-specific, fixed-format fake output tagged ``[MOCK MODE]``.

    The role is derived from the :class:`AgentConfig` (``role`` / ``name``) so
    each pipeline station produces plausible, distinguishable output:

        * PM_agent    -> task analysis + execution plan
        * SWE_agent   -> a code block
        * QA_agent    -> a pass/fail test report
        * DevOps_agent-> a monitoring summary

    Unknown roles fall back to a generic acknowledgement. Every response begins
    with :data:`MOCK_MODE_MARKER` (Requirement 4.4).
    """

    provider = "mock"

    def __init__(
        self, model: str = "mock-model", role: str = "", name: str = "", role_key: str | None = None
    ) -> None:
        super().__init__(model)
        self.role = role
        self.name = name
        # Custom agents (plan D17) pass their kind ("make" / "check") so the answer does not
        # depend on guessing from the agent's name.
        self.role_key = role_key

    @property
    def is_mock(self) -> bool:
        return True

    def call(self, prompt: str, system_prompt: str | None = None) -> str:
        body = self._manifest_body(prompt, system_prompt)
        if body is None:
            body = self._render_body(prompt)
        response = f"{MOCK_MODE_MARKER} {body}"
        # Estimate token usage so cost tracking works end-to-end in mock mode
        # (mock pricing is $0, but token counts remain meaningful for the UI).
        prompt_text = f"{system_prompt or ''}\n{prompt}"
        self.last_usage = LLMUsage(
            input_tokens=estimate_tokens(prompt_text),
            output_tokens=estimate_tokens(response),
        )
        # Mock pacing (plan D17): both engines call this inside asyncio.to_thread (via
        # _run_station -> agent.run -> call_llm), so sleeping here holds a worker thread,
        # not the event loop.
        delay_ms = get_mock_step_delay_ms()
        if delay_ms:
            time.sleep(delay_ms / 1000)
        return response

    # Characters per piece of a streamed Mock answer (plan D15).
    STREAM_CHUNK_CHARS = 8

    def stream(self, prompt: str, system_prompt: str | None = None) -> Iterator[str | StreamReset]:
        """:meth:`call`'s answer in pieces of :attr:`STREAM_CHUNK_CHARS` characters (plan D15).

        Goes through ``self.call`` (not the renderers directly), so a test client that overrides
        ``call`` streams its own answer, and ``last_usage`` is the call's. With
        ``MOCK_STREAM_CHUNK_DELAY_MS`` it waits that long between pieces (like ``call``'s own
        delay, inside the worker thread that runs the station, never on the event loop).
        """

        text = self.call(prompt, system_prompt)
        delay_ms = get_mock_stream_chunk_delay_ms()
        for start in range(0, len(text), self.STREAM_CHUNK_CHARS):
            if start and delay_ms:
                time.sleep(delay_ms / 1000)
            yield text[start:start + self.STREAM_CHUNK_CHARS]

    def _manifest_body(self, prompt: str, system_prompt: str | None) -> str | None:
        """The file manifest a Mock make/SWE hands to the sandbox (execution-station plan E9).

        Only when the system prompt carries the manifest marker, i.e. the lineup has a run seat;
        every other prompt is answered exactly as before. With ``MOCK_RUN_FAIL_FIRST`` the first
        manifest (a prompt without rework feedback) does not compile.
        """

        if not system_prompt or FILE_MANIFEST_MARKER_PREFIX not in system_prompt:
            return None
        if self._role_key() not in ("swe", "make"):
            return None
        match = re.search(re.escape(FILE_MANIFEST_MARKER_PREFIX) + r"([\w,]+)\]\]", system_prompt)
        if match is None:
            return None
        from core.execution.templates import mock_manifest

        first_try = "REWORK" not in prompt and MOCK_REWORK_MARKER not in prompt
        broken = is_mock_run_fail_first() and first_try
        # Several run seats (``template=go,java``): one manifest holding every template's files.
        parts = [mock_manifest(t, broken=broken) for t in match.group(1).split(",")]
        manifest = "".join(p for p in parts if p) or None
        if manifest is None:
            return None
        return "SWE implementation (file manifest)\n" + manifest

    def _role_key(self) -> str:
        """Normalize role/name into one of the known pipeline role keys."""

        if self.role_key is not None:
            return self.role_key
        haystack = f"{self.name} {self.role}".lower()
        if "pm" in haystack or "project manager" in haystack:
            return "pm"
        if "qa" in haystack or "quality" in haystack or "test" in haystack:
            return "qa"
        if "devops" in haystack or "ops" in haystack or "monitor" in haystack:
            return "devops"
        if "swe" in haystack or "engineer" in haystack or "developer" in haystack:
            return "swe"
        return "generic"

    def _render_body(self, prompt: str) -> str:
        """Build the role-specific fixed-format body for a mock response."""

        role_key = self._role_key()
        renderer = {
            "pm": self._render_pm,
            "swe": self._render_swe,
            "qa": self._render_qa,
            "devops": self._render_devops,
            "make": self._render_make,
            "check": self._render_check,
        }.get(role_key, self._render_generic)
        return renderer(prompt)

    @staticmethod
    def _render_pm(prompt: str) -> str:
        return (
            "PM task analysis\n"
            f"Task: {prompt}\n"
            "Analysis: Broke the task into deliverable work items.\n"
            "Execution plan:\n"
            "  1. Clarify requirements and acceptance criteria.\n"
            "  2. Hand off implementation work to SWE_agent.\n"
            "  3. Route the result to QA_agent for verification.\n"
            "Acceptance criteria: pipeline completes and QA reports pass."
        )

    @staticmethod
    def _render_swe(prompt: str) -> str:
        return (
            "SWE implementation\n"
            f"Task: {prompt}\n"
            "```python\n"
            "def solution():\n"
            '    """Mock implementation produced in mock mode."""\n'
            '    return "ok"\n'
            "```"
        )

    @staticmethod
    def _render_qa(prompt: str) -> str:
        return (
            "QA test report\n"
            f"Task: {prompt}\n"
            "Result: PASS\n"
            "Tests run: 3, Passed: 3, Failed: 0\n"
            "Notes: All mock checks passed."
        )

    @staticmethod
    def _render_devops(prompt: str) -> str:
        return (
            "DevOps monitoring report\n"
            "CPU: 12% | Memory: 34% | Disk: 41% | Services: healthy\n"
            "Status: OK\n"
            "Alerts: none"
        )

    @staticmethod
    def _render_make(prompt: str) -> str:
        return (
            "Work output\n"
            f"Task: {prompt}\n"
            "Deliverable: the requested work, produced in mock mode."
        )

    @staticmethod
    def _render_check(prompt: str) -> str:
        # MOCK_CHECK_FAIL_FIRST: reject until the prompt carries rejection feedback, so a Mock
        # run can show a rework deterministically (plan D17).
        passed = not (is_mock_check_fail_first() and MOCK_REWORK_MARKER not in prompt)
        return (
            "Check report\n"
            f"Task: {prompt}\n"
            + ("Findings: none.\nVERDICT: PASS" if passed else "Findings:\n- mock finding to fix\nVERDICT: FAIL")
        )

    @staticmethod
    def _render_generic(prompt: str) -> str:
        return f"Simulated response for: {prompt}"


# ---------------------------------------------------------------------------
# Real-provider client frameworks
# ---------------------------------------------------------------------------


class _RealProviderClient(LLMClient):
    """Shared scaffolding for real-provider clients.

    Validates the API key at construction time (Requirement 4.5) and reads the
    key from the environment. The concrete provider subclasses only implement
    :meth:`call`, where the actual SDK request belongs.
    """

    provider: str = ""

    def __init__(self, model: str, api_key_env: str) -> None:
        super().__init__(model)
        self.api_key_env = api_key_env
        api_key = os.environ.get(api_key_env)
        if not _is_set(api_key):
            # Requirement 4.5: clear message when the configured key is missing.
            raise MissingAPIKeyError(self.provider, api_key_env)
        self._api_key = api_key


class OpenAIClient(_RealProviderClient):
    """OpenAI provider client framework.

    The real SDK call is deferred; the placeholder below marks exactly where
    the ``openai`` request should be issued once the dependency is wired in.
    """

    provider = "openai"

    def call(self, prompt: str, system_prompt: str | None = None) -> str:
        # PLACEHOLDER: issue the real OpenAI chat/completions request here, e.g.
        #   from openai import OpenAI
        #   client = OpenAI(api_key=self._api_key)
        #   resp = client.chat.completions.create(model=self.model, messages=[...])
        #   return resp.choices[0].message.content
        raise NotImplementedError(
            "OpenAIClient real API call is not wired yet. "
            "Configure the OpenAI SDK or use the 'mock' provider."
        )


# The Claude models a project or an agent may be set to (plan D21). Nothing else is
# accepted by the API, so a typo can never silently turn into Mock. Every one of them
# has a price in ``usage_tracker.MODEL_PRICES`` (tests/test_lineup_model.py).
ANTHROPIC_MODELS: tuple[str, ...] = (
    "claude-opus-5-6",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-fable-5-2",
)

# Models that accept ``output_config.effort`` and the server-side fallback beta
# (see specs/anthropic-provider/spec.md D3/D4). Anything else -- Haiku, unknown or
# future models -- goes through the plain ``messages.create`` with no extras, so
# an unsupported parameter never causes a 400. Model ids carry no date suffix.
SERVER_SIDE_FALLBACK_MODELS = frozenset(
    {"claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}
)
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
ANTHROPIC_MAX_TOKENS = 16000
ANTHROPIC_EFFORT = "medium"
# 4xx statuses that are worth retrying (request timeout, conflict, rate limit).
# Every other 4xx (400/401/403/404/413/422...) fails the same way each time.
ANTHROPIC_RETRYABLE_4XX = frozenset({408, 409, 429})


class AnthropicClient(_RealProviderClient):
    """Claude via the official ``anthropic`` SDK (:meth:`call`, and :meth:`stream` for the HUD).

    Request shape (D3/D4): ``max_tokens=16000`` and a single user message; for
    models in :data:`SERVER_SIDE_FALLBACK_MODELS` also ``output_config={"effort":
    "medium"}``, the server-side-fallback beta and ``fallbacks="default"`` via
    ``client.beta.messages.create``. Never sends ``thinking``, ``temperature``,
    ``top_p``, ``top_k`` or ``budget_tokens``.

    The SDK client is built with ``max_retries=0``: retrying is BaseAgent's job,
    so attempts are not multiplied. The API key is read from the environment
    only and never logged or put into an exception message.

    Args:
        sdk_client: Optional pre-built SDK client (tests inject a fake so nothing
            touches the network). When omitted, ``anthropic.Anthropic`` is built
            here with a lazy import.
    """

    provider = "anthropic"

    def __init__(self, model: str, api_key_env: str, *, sdk_client=None) -> None:
        super().__init__(model, api_key_env)
        if sdk_client is None:
            import anthropic  # lazy: Mock mode and tests never load the SDK

            # No ``timeout``: keep the SDK default (10 min read/write, 5 s connect).
            sdk_client = anthropic.Anthropic(api_key=self._api_key, max_retries=0)
        self._sdk = sdk_client

    @property
    def supports_server_side_fallback(self) -> bool:
        return self.model in SERVER_SIDE_FALLBACK_MODELS

    def _build_request(self, prompt: str, system_prompt: str | None) -> dict:
        request: dict = {
            "model": self.model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_prompt:
            request["system"] = system_prompt
        if self.supports_server_side_fallback:
            request["output_config"] = {"effort": ANTHROPIC_EFFORT}
            request["betas"] = [ANTHROPIC_FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    def call(self, prompt: str, system_prompt: str | None = None) -> str:
        # Clear first so a failed call never leaves the previous call's usage.
        self.last_usage = None
        request = self._build_request(prompt, system_prompt)
        try:
            if self.supports_server_side_fallback:
                response = self._sdk.beta.messages.create(**request)
            else:
                response = self._sdk.messages.create(**request)
        except Exception as exc:
            self._mark_non_retryable(exc)
            raise

        # Usage is billed even when the output is unusable, so record it first.
        self.last_usage = self._usage_from(response)
        logger.debug(
            "Anthropic call model=%s stop_reason=%s usage=%s",
            self.model,
            getattr(response, "stop_reason", None),
            self.last_usage,
        )

        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason in ("end_turn", "stop_sequence"):
            return self._text_from(response)
        if stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) or "unspecified"
            raise LLMRefusalError(
                f"Claude refused the request (model {self.model}, category: {category})."
            )
        if stop_reason == "max_tokens":
            raise LLMTruncatedError(
                f"Claude's output was truncated at max_tokens={ANTHROPIC_MAX_TOKENS} "
                f"(model {self.model}); shorten the task or split it up."
            )
        raise LLMUnexpectedStopError(
            f"Unexpected stop_reason {stop_reason!r} from Claude (model {self.model})."
        )

    def stream(self, prompt: str, system_prompt: str | None = None) -> Iterator[str | StreamReset]:
        """Stream Claude's answer (plan D15, live-action-hud Task 29).

        The same request as :meth:`call` through ``messages.stream`` (``beta.messages.stream``
        for the server-side fallback models). Only ``text_delta`` pieces are yielded (never
        thinking, as ``text_stream`` does); a ``fallback`` block yields :data:`STREAM_RESET` (the
        declined model's partial output is discarded, the fallback model answers from the
        start). At the end the final message gets :meth:`call`'s checks: usage first, then
        ``stop_reason`` -- a refusal or truncation is raised after the pieces already sent. A
        failure mid-stream (an ``error`` event becomes the SDK's ``APIStatusError``; a dropped
        connection, an ``httpx`` error) is raised as it is, tagged like :meth:`call`'s.
        """

        self.last_usage = None
        request = self._build_request(prompt, system_prompt)
        try:
            if self.supports_server_side_fallback:
                manager = self._sdk.beta.messages.stream(**request)
            else:
                manager = self._sdk.messages.stream(**request)
            with manager as events:
                for event in events:
                    kind = getattr(event, "type", None)
                    if kind == "content_block_start":
                        if getattr(getattr(event, "content_block", None), "type", None) == "fallback":
                            yield STREAM_RESET
                    elif kind == "content_block_delta":
                        delta = getattr(event, "delta", None)
                        if getattr(delta, "type", None) == "text_delta":
                            yield delta.text
                final = events.get_final_message()
        except Exception as exc:
            self._mark_non_retryable(exc)
            raise

        self.last_usage = self._usage_from(final)
        logger.debug(
            "Anthropic stream model=%s stop_reason=%s usage=%s",
            self.model,
            getattr(final, "stop_reason", None),
            self.last_usage,
        )
        stop_reason = getattr(final, "stop_reason", None)
        if stop_reason in ("end_turn", "stop_sequence"):
            self._text_after_fallback(final)  # no text at all is an error, as for call()
            return
        if stop_reason == "refusal":
            details = getattr(final, "stop_details", None)
            category = getattr(details, "category", None) or "unspecified"
            raise LLMRefusalError(
                f"Claude refused the request (model {self.model}, category: {category})."
            )
        if stop_reason == "max_tokens":
            raise LLMTruncatedError(
                f"Claude's output was truncated at max_tokens={ANTHROPIC_MAX_TOKENS} "
                f"(model {self.model}); shorten the task or split it up."
            )
        raise LLMUnexpectedStopError(
            f"Unexpected stop_reason {stop_reason!r} from Claude (model {self.model})."
        )

    @classmethod
    def _text_after_fallback(cls, message) -> str:
        """The answer of a streamed message: the text blocks after the last ``fallback`` block
        (a non-streamed response never has output before it, so :meth:`_text_from` joins all)."""

        content = list(getattr(message, "content", None) or [])
        last = max((i for i, b in enumerate(content) if getattr(b, "type", None) == "fallback"), default=-1)
        return cls._text_from(SimpleNamespace(content=content[last + 1:]))

    @staticmethod
    def _mark_non_retryable(exc: Exception) -> None:
        """Tag permanent 4xx failures so BaseAgent does not retry them.

        The original exception object is re-raised unchanged (same type and
        message); only a ``retryable = False`` attribute is added. Rate limits
        (429), connection errors (no status), timeouts (408), conflicts (409) and
        5xx keep the default and stay retryable.
        """

        status = getattr(exc, "status_code", None)
        if (
            isinstance(status, int)
            and 400 <= status < 500
            and status not in ANTHROPIC_RETRYABLE_4XX
        ):
            exc.retryable = False

    @staticmethod
    def _text_from(response) -> str:
        # The first block may be a thinking block: only join the text blocks.
        parts = [
            block.text
            for block in (getattr(response, "content", None) or [])
            if getattr(block, "type", None) == "text"
        ]
        text = "".join(parts)
        if not text:
            raise LLMUnexpectedStopError("Claude returned no text content.")
        return text

    @staticmethod
    def _usage_from(response) -> LLMUsage | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        input_tokens = (
            (getattr(usage, "input_tokens", 0) or 0)
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        )
        return LLMUsage(
            input_tokens=input_tokens,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
        )


# Registry of real-provider clients, keyed by provider name.
_REAL_CLIENTS: dict[str, type[_RealProviderClient]] = {
    "openai": OpenAIClient,
    "anthropic": AnthropicClient,
}


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_llm_client(agent_config: AgentConfig, mock_role_key: str | None = None) -> LLMClient:
    """Return the appropriate :class:`LLMClient` for an agent config.

    Selection rules:
        * ``FORCE_MOCK`` is set (``1``/``true``/``yes``) -> :class:`MockLLMClient`,
          before any other rule and without looking at API keys.
        * ``llm_provider == "mock"`` -> :class:`MockLLMClient` (explicit opt-in).
        * The referenced ``api_key_env`` is not set -> :class:`MockLLMClient`,
          so the pipeline still runs with simulated output (Requirement 4.3).
        * A provider without a real-client implementation (e.g. ``gemini``)
          -> :class:`MockLLMClient` as a safe fallback.
        * Otherwise -> the matching real-provider client
          (:class:`OpenAIClient` / :class:`AnthropicClient`).

    Args:
        agent_config: The agent's parsed configuration.
        mock_role_key: When a Mock is returned, the renderer it uses (custom agents pass
            ``"make"`` / ``"check"``); ``None`` keeps guessing from the name and role.

    Returns:
        A ready-to-use LLM client. Never raises for a missing key: it degrades
        to mock mode instead.
    """

    provider = (agent_config.llm_provider or "").lower()

    # FORCE_MOCK wins over everything, before any API-key check: no real client is
    # ever constructed, whatever the agent config or the environment says.
    if is_force_mock():
        logger.info(
            "FORCE_MOCK is set; agent '%s' (provider '%s') uses MockLLMClient.",
            agent_config.name,
            provider,
        )
        return _mock_for(agent_config, mock_role_key)

    if provider == "mock":
        logger.info(
            "Agent '%s' uses the mock provider; returning MockLLMClient.",
            agent_config.name,
        )
        return _mock_for(agent_config, mock_role_key)

    api_key_env = agent_config.api_key_env
    if not _is_set(os.environ.get(api_key_env)):
        logger.info(
            "API key env '%s' for agent '%s' (provider '%s') is not set; "
            "falling back to mock mode.",
            api_key_env,
            agent_config.name,
            provider,
        )
        return _mock_for(agent_config, mock_role_key)

    client_cls = _REAL_CLIENTS.get(provider)
    if client_cls is None:
        logger.warning(
            "No real client implemented for provider '%s' (agent '%s'); "
            "falling back to mock mode.",
            provider,
            agent_config.name,
        )
        return _mock_for(agent_config, mock_role_key)

    return client_cls(model=agent_config.llm_model, api_key_env=api_key_env)


def _mock_for(agent_config: AgentConfig, role_key: str | None = None) -> MockLLMClient:
    """Build a :class:`MockLLMClient` seeded from an agent config."""

    return MockLLMClient(
        model=agent_config.llm_model or "mock-model",
        role=agent_config.role,
        name=agent_config.name,
        role_key=role_key,
    )
