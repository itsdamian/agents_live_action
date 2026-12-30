"""The execution station's agent (execution-station plan E9): no LLM, it runs commands.

``run`` mirrors :meth:`BaseAgent.run` -- it never raises and returns an :class:`AgentResult` --
so the pipeline can drive it through the same ``_run_station`` path. ``success=False`` means an
infrastructure error (runner down, workspace cannot be built): the task fails without a rework.
A build/test failure is ``success=True`` with ``meta["passed"] == False``.

``context`` keys: ``manifest`` (a parsed :class:`Manifest`, required), ``on_progress`` (optional
``callable(text, index, total)``, called from the worker thread before each command),
``files`` (optional: the whole workspace, instead of the project with the manifest on top) and
``wait_for_runner_s`` (optional: give a runner that does not answer yet this long to start).
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from pathlib import Path

import config
from agents.base_agent import _LOG_TIMESTAMP_FMT, LOGS_DIRNAME, AgentResult
from core.execution.manifest import Manifest
from core.execution.report import (
    CommandRun,
    ExecutionOutcome,
    full_report,
    qa_report,
    rework_feedback,
)
from core.execution.runner_client import Runner, RunnerError, RunnerUnavailable
from core.execution.settings import ExecutionSettings
from core.execution.workspace import WorkspaceError, build_tar, build_workspace
from models.lineup import short_image_name
from models.task import Task

logger = logging.getLogger(__name__)

RUNNER_POLL_S = 1.0

# The sandbox lives total_timeout_s + this long if nobody deletes it (RUNNER_TTL_MARGIN_S, default 120).


class RunAgent:
    def __init__(
        self,
        name: str,
        settings: ExecutionSettings,
        runner: Runner | None,
        projects_dir: str | Path | None = None,
    ) -> None:
        self.name = name
        self.settings = settings
        self.runner = runner
        self._projects_dir = Path(projects_dir) if projects_dir is not None else None

    # -- public --

    def run(self, task: Task, context: dict | None = None, project_path: str | Path | None = None, *,
            on_token=None) -> AgentResult:
        # ``on_token`` (plan D15) is accepted for the station runner's sake; an execution seat calls no model.
        context = context or {}
        manifest: Manifest = context.get("manifest") or Manifest()
        on_progress = context.get("on_progress")
        start = time.perf_counter()
        outcome = ExecutionOutcome(
            passed=False,
            image=self.settings.image,
            files=len(manifest.files),
            rejected=[(r.path, r.reason) for r in manifest.rejected],
            notes=list(manifest.notes),
        )
        error: str | None = None
        away = False  # the runner: trying again may help
        try:
            # Not an author mistake, so no rework: the station is switched off (settings or RUNNER_MODE).
            if not self.settings.enabled:
                raise RunnerUnavailable("這個專案沒有啟用執行站（請在「執行環境」啟用）")
            if self.runner is None:
                raise RunnerUnavailable("runner 沒有啟用（RUNNER_MODE=off）")
            files = context.get("files")
            if files is not None:
                outcome.files = len(files)
            if manifest.empty and files is None:
                outcome.empty_manifest = True
            else:
                self._wait_for_runner(context.get("wait_for_runner_s") or 0, on_progress)
                self._execute(task, manifest, project_path, outcome, on_progress, files)
        except (RunnerError, WorkspaceError) as exc:
            error, away = str(exc), self.runner is not None and isinstance(exc, RunnerUnavailable)
        except Exception as exc:  # noqa: BLE001 - never crash the pipeline
            logger.exception("Run station %s failed on task %s", self.name, task.id)
            error = f"{type(exc).__name__}: {exc}"
        elapsed = time.perf_counter() - start
        outcome.total_ms = int(elapsed * 1000)
        log_path = self._write_log(task, project_path, outcome, elapsed, error)
        meta = {
            "passed": outcome.passed,
            "files": outcome.files,
            "rejected_paths": [p for p, _ in outcome.rejected],
            "commands": [c.public() for c in outcome.commands],
            "report_full": full_report(outcome),
            "report_qa": qa_report(outcome),
            "feedback": rework_feedback(outcome) if not outcome.passed else "",
            **({"runner_away": True} if away else {}),
        }
        return AgentResult(
            agent_name=self.name,
            task_id=task.id,
            success=error is None,
            output=None if error else meta["report_qa"],
            error=error,
            execution_time=elapsed,
            log_path=str(log_path) if log_path else None,
            provider="sandbox",
            llm_model=short_image_name(self.settings.image),
            input_tokens=0,
            output_tokens=0,
            meta=meta,
        )

    # -- internals --

    def _plan(self, manifest: Manifest) -> list[CommandRun]:
        runs = [
            CommandRun(list(c.argv), required=c.required, fail_on_output=c.fail_on_output)
            for c in self.settings.commands
        ]
        runs += [CommandRun(list(c.argv), required=False, suggested=True) for c in manifest.commands if c.run]
        return runs

    def _wait_for_runner(self, seconds: float, on_progress) -> None:
        """Return when the runner answers, or when the time is up (``create`` then says what is wrong)."""

        health = getattr(self.runner, "health", None)
        if seconds <= 0 or health is None:
            return
        deadline, told = time.monotonic() + seconds, False
        while True:
            try:
                if health().get("docker"):
                    return
            except RunnerError:
                pass
            if time.monotonic() >= deadline:
                return
            if on_progress and not told:
                on_progress("等待 runner 啟動…", 0, 0)
                told = True
            time.sleep(RUNNER_POLL_S)

    def _execute(self, task, manifest, project_path, outcome, on_progress, files=None) -> None:
        if files is not None:
            tar = build_tar(files)
        else:
            tar = build_workspace(project_path or ".", manifest.files, self.settings.exclude)
        runs = self._plan(manifest)
        # Suggestions the allowlist refused are listed (not run) so the report explains them.
        skipped = [
            CommandRun(list(c.argv), required=False, suggested=True, skipped_reason=c.skip_reason)
            for c in manifest.commands
            if not c.run
        ]
        cmd_timeouts = [c.timeout_s for c in self.settings.commands] + [self.settings.total_timeout_s] * (
            len(runs) - len(self.settings.commands)
        )
        owner = {}
        if getattr(self.runner, "takes_owner", False):  # a task is in one seat at a time
            owner["owner"] = f"{Path(project_path or '.').resolve().name}/{task.id}/{self.name}"
        ws_id = self.runner.create(
            self.settings.image, dict(self.settings.env), tar,
            ttl_s=self.settings.total_timeout_s + config.get_runner_ttl_margin_s(), label=task.id, **owner,
        )
        try:
            deadline = time.monotonic() + self.settings.total_timeout_s
            stop_reason: str | None = None
            for i, (run, limit) in enumerate(zip(runs, cmd_timeouts), start=1):
                outcome.commands.append(run)
                if stop_reason:
                    run.skipped_reason = stop_reason
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    stop_reason = "因整體逾時未執行"
                    run.skipped_reason = stop_reason
                    continue
                if on_progress:
                    on_progress(f"執行 `{run.cmdline}`（{i}/{len(runs)}）", i, len(runs))
                res = self.runner.exec(ws_id, run.argv, timeout_s=max(1, min(limit, math.ceil(remaining))))
                run.exit_code = res.exit_code
                run.duration_ms = res.duration_ms
                run.timed_out = res.timed_out
                run.truncated = res.truncated
                run.output = res.output
                if res.timed_out:
                    stop_reason = "因逾時未執行"  # the runner killed the whole sandbox
            outcome.commands.extend(skipped)
            outcome.passed = all(c.ok for c in outcome.commands if c.required and not c.suggested)
        finally:
            try:
                self.runner.delete(ws_id)
            except RunnerError as exc:  # the sandbox TTL removes it anyway
                logger.warning("Could not delete workspace %s: %s", ws_id, exc)

    def _write_log(self, task, project_path, outcome, elapsed, error) -> Path | None:
        """Commands and results only; never workspace file contents or command output (E9)."""

        try:
            base = Path(project_path) if project_path is not None else self._projects_dir
            if base is None:
                return None
            logs = base / LOGS_DIRNAME
            logs.mkdir(parents=True, exist_ok=True)
            path = logs / f"{datetime.now().strftime(_LOG_TIMESTAMP_FMT)}_{self.name}_{task.id}.log"
            lines = [
                f"agent: {self.name}",
                "role: execution station",
                f"task_id: {task.id}",
                f"image: {outcome.image}",
                f"status: {'FAILED' if error else 'SUCCESS'}",
                f"passed: {outcome.passed}",
                f"files: {outcome.files}",
                f"execution_time_seconds: {elapsed:.4f}",
                f"logged_at: {datetime.now().isoformat()}",
                "",
            ]
            for p, why in outcome.rejected:
                lines.append(f"rejected: {p} ({why})")
            for c in outcome.commands:
                lines.append(
                    f"command: {c.cmdline} | {c.status()} | exit={c.exit_code} | {c.duration_ms}ms"
                    f"{' | truncated' if c.truncated else ''}"
                )
            if error:
                lines += ["", f"error: {error}"]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return path
        except OSError as exc:  # pragma: no cover
            logger.warning("Failed to write run log for %s: %s", task.id, exc)
            return None
