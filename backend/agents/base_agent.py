"""Abstract base class shared by every pipeline agent.

Concrete agents (PM / SWE / QA / DevOps) subclass :class:`BaseAgent` and
implement a single method, :meth:`process`, which turns a task (plus the
upstream context handed over by the previous station) into this agent's text
output. Everything that is *not* agent-specific lives here so subclasses stay
small and never re-implement it (see steering ``structure.md``: "Agent 日誌統一
由 base_agent.py 寫入，不要在各 agent 子類別重複實作"):

* **Retry** — :meth:`call_llm` wraps every LLM request in a ``tenacity`` retry
  with exponential backoff, attempting at most ``max_retries`` times as
  configured on the :class:`~models.agent.AgentConfig` (design "LLM 呼叫失敗").
* **Logging** — :meth:`run` writes one log file per task execution to
  ``projects/{project}/logs/{timestamp}_{agent_name}_{task_id}.log`` capturing
  the input prompt(s), the output response(s), and the execution time
  (Requirements 9.1, 9.2).
* **Error handling** — if ``process`` (or the retried LLM call underneath it)
  ultimately raises, :meth:`run` captures the error, logs it, marks the task
  ``failed``, and returns a failed :class:`AgentResult` instead of propagating,
  so one bad task never crashes the whole pipeline (Requirement 6.5).

Requirements:
    9.1 (create a per-task log file named
         ``{timestamp}_{agent_name}_{task_id}.log`` under the project's logs/),
    9.2 (write the input prompt, output response, and execution time to it),
    6.5 (catch agent exceptions, log them, mark the task failed, do not crash
         the pipeline).
"""

from __future__ import annotations

import logging
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from core.llm_client import FILE_MANIFEST_MARKER_PREFIX, STREAM_RESET, LLMClient, get_llm_client
from core.project_scanner import DEFAULT_PROJECTS_DIR
from models.agent import AgentConfig
from models.task import Status, Task

logger = logging.getLogger(__name__)

# What a token sink receives (plan D15; live-action-hud Task 30): ``on_token(kind, value)``.
#   TOKEN_ATTEMPT, n   -- an LLM attempt starts (n counts every attempt of the run: 1, 2, ...);
#   TOKEN_TEXT, piece  -- a piece of the answer as the model streams it;
#   TOKEN_RESET, None  -- drop what this attempt streamed so far (a server-side fallback, Task 29).
# The sink is called from the thread that runs the agent; a sink that raises is logged and ignored.
TOKEN_ATTEMPT = "attempt"
TOKEN_TEXT = "text"
TOKEN_RESET = "reset"
TokenSink = Callable[[str, object], None]

# Subdirectory (relative to a project root) where per-task logs are written.
LOGS_DIRNAME = "logs"

# Timestamp format used in log filenames, e.g. 20260613_120000. Matches the
# design example: ``20260613_120000_PM_agent_task-001.log``.
_LOG_TIMESTAMP_FMT = "%Y%m%d_%H%M%S"

# Task 26c: the pipeline is text-only -- nothing can run code. Told to real LLMs only (built-in
# SWE / QA and custom check agents), so Mock output and token counts stay unchanged. One
# constant, keyed by the language of the prompt it is appended to, so a future run station can
# drop it in one place.
NO_EXECUTION_NOTE = {
    "en": (
        "Note: this pipeline is text-only. No agent can run code, compile, or execute tests, "
        "and no execution output will ever be available. Do not claim that you ran, compiled "
        "or tested anything. Reviewers judge by reading and reasoning about the code and must "
        "not fail work solely because execution output is missing; they may list the commands "
        "that should be run."
    ),
    "zh": (
        "注意：這條流水線只處理文字，沒有任何 agent 能執行程式、編譯或跑測試，也不會有任何執行輸出。"
        "不要聲稱你執行、編譯或測試過任何東西。審查者以閱讀程式碼與推理判斷，"
        "不能只因為缺少執行輸出就判 FAIL；可以列出應該執行的指令。"
    ),
}

# Told to real LLMs when the task is written in Chinese, Japanese or Korean: the built-in prompts are
# English, and a reviewer reading English prompts and reports tends to answer in English.
ANSWER_LANGUAGE_NOTE = (
    "Write your answer in the language of the task's title and description (Traditional Chinese stays "
    "Traditional Chinese). Keep code, identifiers, commands, file paths and any required verdict line, "
    "such as 'Result: PASS' or 'Result: FAIL', exactly as specified, in English."
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

# With a run (execution) seat in the lineup (execution-station plan E6): the make seats in front
# of it hand over files, the reviewers behind it get the real execution report.

def file_manifest_marker(template: str) -> str:
    return f"{FILE_MANIFEST_MARKER_PREFIX}{template}]]"


FILE_MANIFEST_NOTE = {
    "en": (
        "Note: after you, a sandbox will build and test your work (no network, only the standard "
        "toolchain; the sandbox runs the project's configured commands, you cannot run anything yourself). "
        "Hand over every file as a fenced block whose info string carries the project-relative path, e.g. "
        "```go path=core/hello.go. Blocks without path= are not placed in the sandbox. Paths must be "
        "relative (no absolute paths, no .., nothing under .git, .env*, agents/, deliverables/, logs/). "
        "Include everything needed to compile, including the module file. You may suggest extra commands "
        "in one ```run-commands block holding a JSON array of argv arrays; only allow-listed programs run. "
        "If you receive an execution report, fix exactly what it shows. {marker}"
    ),
    "zh": (
        "注意：你之後會有一個沙盒實際編譯並測試你的成果（沒有網路、只有標準工具鏈；沙盒執行專案設定好的指令，"
        "你自己不能執行任何東西）。請把每個檔案放在帶專案內相對路徑的程式碼區塊，例如 ```go path=core/hello.go；"
        "沒有 path= 的區塊不會放進沙盒。路徑必須是相對路徑（不可用絕對路徑、..，也不可放在 .git、.env*、"
        "agents/、deliverables/、logs/ 底下）。要包含編譯所需的一切，包括模組檔。可以用一個 ```run-commands "
        "區塊（JSON 陣列，每個元素是 argv 陣列）建議額外指令，只有允許清單內的程式會執行。"
        "收到執行報告時，請精準修正報告顯示的問題。{marker}"
    ),
}

EXECUTION_REPORT_NOTE = {
    "en": (
        "Note: the upstream execution report shows the real result of building and testing the code "
        "in a sandbox. Base your judgement of whether it compiles and passes its tests on that report; "
        "judge everything else by reading the code."
    ),
    "zh": (
        "注意：上游的執行報告是程式碼在沙盒中實際編譯與測試的結果。能否編譯、測試是否通過，"
        "以該報告為準；其餘部分依程式碼審查判斷。"
    ),
}


def file_manifest_note(template: str, lang: str = "en") -> str:
    """The manifest note for ``template``, or for several joined with commas (``"go,java"``: the
    lineup has more than one run seat after this seat). One template gives exactly the old text."""

    from core.execution.templates import TEMPLATE_HINTS

    note = FILE_MANIFEST_NOTE[lang].format(marker=file_manifest_marker(template))
    hints = [h for t in template.split(",") if (h := TEMPLATE_HINTS.get(t, {}).get(lang))]
    return " ".join([note, *hints])


@dataclass
class AgentResult:
    """Outcome of a single :meth:`BaseAgent.run` call.

    Returned in both the success and failure cases so callers (the pipeline)
    can react without having to catch exceptions.
    """

    agent_name: str
    task_id: str
    success: bool
    output: str | None = None
    error: str | None = None
    execution_time: float = 0.0
    log_path: str | None = None
    # Ordered (prompt, response) pairs captured during the run, oldest first.
    interactions: list[tuple[str, str]] = field(default_factory=list)
    # LLM token usage accumulated across this run's calls (task 16).
    provider: str = "unknown"
    llm_model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    # Station-specific details (the execution station puts ``passed`` and per-command results here).
    meta: dict | None = None


class BaseAgent(ABC):
    """Abstract base for all agents in the PM -> SWE -> QA pipeline.

    Subclasses implement :meth:`process` and typically call :meth:`call_llm`
    from within it. Orchestration (timing, retry, logging, error handling) is
    provided by :meth:`run`, which subclasses do not override.

    Args:
        config: The agent's parsed configuration. ``max_retries`` bounds the
            LLM retry attempts and ``system_prompt`` is used as the default
            system prompt for :meth:`call_llm`.
        llm_client: LLM client to use. When omitted, one is built from
            ``config`` via :func:`~core.llm_client.get_llm_client` (which falls
            back to mock mode when no API key is configured).
        projects_dir: Root ``projects/`` directory. Only used as a fallback for
            resolving log paths when :meth:`run` is not given an explicit
            ``project_path``. Defaults to the repo-root ``projects/`` dir.
        retry_wait_multiplier: Exponential-backoff multiplier (seconds) between
            LLM retries. Tests may pass ``0`` to disable waiting.
        retry_wait_max: Upper bound (seconds) on the backoff wait.
    """

    def __init__(
        self,
        config: AgentConfig,
        llm_client: LLMClient | None = None,
        projects_dir: str | Path | None = None,
        retry_wait_multiplier: float = 1.0,
        retry_wait_max: float = 10.0,
    ) -> None:
        self.config = config
        self.name = config.name
        self.llm_client = llm_client if llm_client is not None else get_llm_client(config)
        self._projects_dir = (
            Path(projects_dir) if projects_dir is not None else DEFAULT_PROJECTS_DIR
        )
        self._retry_wait_multiplier = retry_wait_multiplier
        self._retry_wait_max = retry_wait_max
        # (prompt, response) pairs captured during the current run; reset at the
        # start of every run() so logs only reflect that execution.
        self._interactions: list[tuple[str, str]] = []
        # Token usage accumulated across the current run's LLM calls (task 16).
        self._input_tokens = 0
        self._output_tokens = 0
        # The current run's token sink (None: plain call(), as before) and its attempt count.
        self._token_sink: TokenSink | None = None
        self._attempt = 0

    # -- subclass contract ---------------------------------------------------

    @abstractmethod
    def process(self, task: Task, context: dict | None = None) -> str:
        """Produce this agent's output for ``task``.

        Implementations build a prompt from the task and the upstream
        ``context`` (the previous station's output), obtain a response via
        :meth:`call_llm`, and return the agent's textual output.

        Should raise on unrecoverable failure; :meth:`run` converts a raised
        exception into a failed :class:`AgentResult` (Requirement 6.5).

        Args:
            task: The task being processed.
            context: Optional upstream context (e.g. ``{"pm_output": "..."}``).

        Returns:
            The agent's output text.
        """
        raise NotImplementedError

    # -- LLM access with retry ----------------------------------------------

    # Set by the runtime when the lineup has a run seat (see models.lineup.execution_mode_for):
    # ("manifest", template) for a make seat in front of it, ("report", template) for a reviewer
    # behind it. ``None`` (the default, and every lineup without a run seat) keeps the text-only note.
    execution_mode: tuple[str, str] | None = None

    def with_no_execution_note(self, system_prompt: str | None, lang: str = "en") -> str | None:
        """``system_prompt`` plus the note matching this agent's lineup, for a real LLM.

        Without a run seat that is :data:`NO_EXECUTION_NOTE`; with one, :data:`FILE_MANIFEST_NOTE`
        (make seats in front of it) or :data:`EXECUTION_REPORT_NOTE` (reviewers behind it). A Mock
        gets no note, except the bare manifest marker that makes the Mock SWE emit a file manifest.
        """

        mode = self.execution_mode
        if mode is None:
            if self.llm_client.is_mock:
                return system_prompt
            note = NO_EXECUTION_NOTE[lang]
        else:
            kind, template = mode
            if kind == "manifest":
                note = file_manifest_marker(template) if self.llm_client.is_mock else file_manifest_note(template, lang)
            else:
                if self.llm_client.is_mock:
                    return system_prompt
                note = EXECUTION_REPORT_NOTE[lang]
        return f"{system_prompt}\n\n{note}" if system_prompt else note

    # Whether the task being processed is written in Chinese, Japanese or Korean (set by _run).
    _cjk_task: bool = False

    def call_llm(self, prompt: str, system_prompt: str | None = None) -> str:
        """Call the LLM with exponential-backoff retry, capturing the exchange.

        The call is retried up to ``config.max_retries`` times (at least once)
        with exponential backoff between attempts (design "LLM 呼叫失敗"). The
        final prompt/response pair is recorded so :meth:`run` can write it to
        the task log (Requirement 9.2).

        Args:
            prompt: The task prompt to send.
            system_prompt: System prompt override. Defaults to the agent's
                configured ``system_prompt``.

        Returns:
            The LLM's text response.

        Raises:
            Exception: Re-raises the last error if every attempt fails.
        """

        resolved_system_prompt = (
            system_prompt if system_prompt is not None else self.config.system_prompt
        )
        if self._cjk_task and not self.llm_client.is_mock:
            resolved_system_prompt = "\n\n".join(filter(None, [resolved_system_prompt, ANSWER_LANGUAGE_NOTE]))
        attempts = max(1, self.config.max_retries)

        retryer = Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(
                multiplier=self._retry_wait_multiplier,
                max=self._retry_wait_max,
            ),
            retry=retry_if_exception(lambda exc: getattr(exc, "retryable", True) is not False),
            reraise=True,
        )

        response = retryer(self._call_and_count, prompt, resolved_system_prompt)
        self._interactions.append((prompt, response))
        return response

    def _call_and_count(self, prompt: str, system_prompt: str | None) -> str:
        """One LLM attempt, adding its token usage to this run's totals (task 16).

        Every attempt is billed by the provider, so usage is added per attempt:
        retries add up, and so does a call that ran but whose output was
        unusable (e.g. a refusal or a truncated reply). ``last_usage`` is cleared
        first, so an attempt that reports nothing (``None``) contributes nothing
        and a stale value from an earlier call is never billed twice.
        """

        if hasattr(self.llm_client, "last_usage"):
            self.llm_client.last_usage = None
        try:
            if self._token_sink is None:
                response = self.llm_client.call(prompt, system_prompt)
            else:
                response = self._stream_attempt(prompt, system_prompt)
        finally:
            usage = getattr(self.llm_client, "last_usage", None)
            if usage is not None:
                self._add_usage(usage)
        return response

    def _stream_attempt(self, prompt: str, system_prompt: str | None) -> str:
        """One attempt through ``llm_client.stream``, every piece to the sink (plan D15).

        The answer is the pieces after the last ``STREAM_RESET`` joined (what ``call`` returns);
        an error raised by the stream (also after some pieces) goes to the retry loop as ``call``'s
        would.
        """

        self._attempt += 1
        self._notify(TOKEN_ATTEMPT, self._attempt)
        pieces: list[str] = []
        for piece in self.llm_client.stream(prompt, system_prompt):
            if piece is STREAM_RESET:
                pieces.clear()
                self._notify(TOKEN_RESET, None)
            else:
                pieces.append(piece)
                self._notify(TOKEN_TEXT, piece)
        return "".join(pieces)

    def _notify(self, kind: str, value: object) -> None:
        sink = self._token_sink
        if sink is None:
            return
        try:
            sink(kind, value)
        except Exception:  # the live view never decides the station's outcome
            logger.exception("Token sink of agent %s failed on %s", self.name, kind)

    def _add_usage(self, usage) -> None:
        self._input_tokens += usage.input_tokens
        self._output_tokens += usage.output_tokens

    # -- orchestration -------------------------------------------------------

    def run(
        self,
        task: Task,
        context: dict | None = None,
        project_path: str | Path | None = None,
        *,
        on_token: TokenSink | None = None,
    ) -> AgentResult:
        """Process ``task`` end-to-end: time it, log it, and handle failures.

        On success the task's output is returned in an :class:`AgentResult` and
        a log file is written. If :meth:`process` raises (including after the
        LLM retries are exhausted), the error is captured and logged, the task
        is marked :attr:`~models.task.Status.FAILED`, and a failed
        :class:`AgentResult` is returned rather than propagating the exception
        (Requirement 6.5).

        Args:
            task: The task to process.
            context: Optional upstream context passed to :meth:`process`.
            project_path: Project root under which the ``logs/`` directory
                lives. Falls back to ``<projects_dir>/<project inferred from
                nothing>`` — callers (the pipeline) should pass this explicitly.
            on_token: Optional token sink (plan D15): every LLM attempt then goes
                through ``llm_client.stream`` and reports ``TOKEN_ATTEMPT`` / ``TOKEN_TEXT``
                / ``TOKEN_RESET`` to it. ``None`` keeps the plain ``call`` path; the result
                is the same either way.

        Returns:
            An :class:`AgentResult` describing the outcome.
        """

        self._token_sink = on_token
        self._attempt = 0
        try:
            return self._run(task, context, project_path)
        finally:
            self._token_sink = None

    def _run(self, task: Task, context: dict | None, project_path: str | Path | None) -> AgentResult:
        self._interactions = []
        self._input_tokens = 0
        self._output_tokens = 0
        self._cjk_task = bool(_CJK_RE.search(f"{task.title}\n{task.description}"))
        start = time.perf_counter()

        try:
            output = self.process(task, context)
        except Exception as exc:  # Requirement 6.5: never crash the pipeline.
            elapsed = time.perf_counter() - start
            logger.exception(
                "Agent %s failed processing task %s: %s", self.name, task.id, exc
            )
            task.status = Status.FAILED
            log_path = self._write_log(task, project_path, elapsed, error=exc)
            return AgentResult(
                agent_name=self.name,
                task_id=task.id,
                success=False,
                output=None,
                error=str(exc),
                execution_time=elapsed,
                log_path=str(log_path) if log_path is not None else None,
                interactions=list(self._interactions),
                provider=getattr(self.llm_client, "provider", "unknown"),
                llm_model=self.config.llm_model,
                input_tokens=self._input_tokens,
                output_tokens=self._output_tokens,
            )

        elapsed = time.perf_counter() - start
        log_path = self._write_log(task, project_path, elapsed, error=None)
        return AgentResult(
            agent_name=self.name,
            task_id=task.id,
            success=True,
            output=output,
            error=None,
            execution_time=elapsed,
            log_path=str(log_path) if log_path is not None else None,
            interactions=list(self._interactions),
            provider=getattr(self.llm_client, "provider", "unknown"),
            llm_model=self.config.llm_model,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
        )

    # -- logging -------------------------------------------------------------

    def _resolve_logs_dir(self, project_path: str | Path | None) -> Path:
        """Return the ``logs/`` directory for a run, creating it if needed."""

        base = Path(project_path) if project_path is not None else self._projects_dir
        logs_dir = base / LOGS_DIRNAME
        logs_dir.mkdir(parents=True, exist_ok=True)
        return logs_dir

    def _log_filename(self, task_id: str, when: datetime | None = None) -> str:
        """Build the ``{timestamp}_{agent_name}_{task_id}.log`` filename."""

        stamp = (when or datetime.now()).strftime(_LOG_TIMESTAMP_FMT)
        return f"{stamp}_{self.name}_{task_id}.log"

    def _write_log(
        self,
        task: Task,
        project_path: str | Path | None,
        execution_time: float,
        error: BaseException | None = None,
    ) -> Path | None:
        """Write the per-task execution log file (Requirements 9.1, 9.2).

        Captures the input prompt(s), the output response(s), and the execution
        time; on failure the captured error is appended. Log writing must never
        itself break the pipeline, so any I/O error here is swallowed with a
        warning and ``None`` is returned.
        """

        try:
            logs_dir = self._resolve_logs_dir(project_path)
            log_path = logs_dir / self._log_filename(task.id)
            log_path.write_text(
                self._render_log(task, execution_time, error), encoding="utf-8"
            )
            return log_path
        except OSError as exc:  # pragma: no cover - defensive I/O guard
            logger.warning(
                "Failed to write log for agent %s / task %s: %s",
                self.name,
                task.id,
                exc,
            )
            return None

    def _render_log(
        self,
        task: Task,
        execution_time: float,
        error: BaseException | None,
    ) -> str:
        """Render the human-readable contents of a task log file."""

        status = "FAILED" if error is not None else "SUCCESS"
        lines: list[str] = [
            f"agent: {self.name}",
            f"role: {self.config.role}",
            f"task_id: {task.id}",
            f"task_title: {task.title}",
            f"llm_model: {self.config.llm_model}",
            f"mock_mode: {self.llm_client.is_mock}",
            f"status: {status}",
            f"execution_time_seconds: {execution_time:.4f}",
            f"logged_at: {datetime.now().isoformat()}",
            "",
        ]

        if self._interactions:
            for index, (prompt, response) in enumerate(self._interactions, start=1):
                lines.append(f"=== interaction {index} ===")
                lines.append("--- input prompt ---")
                lines.append(prompt)
                lines.append("--- output response ---")
                lines.append(response)
                lines.append("")
        else:
            lines.append("(no LLM interaction recorded)")
            lines.append("")

        if error is not None:
            lines.append("--- error ---")
            lines.append(f"{type(error).__name__}: {error}")
            lines.append("")

        return "\n".join(lines)
