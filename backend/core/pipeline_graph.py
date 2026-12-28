"""LangGraph engine for the pipeline (``PIPELINE_ENGINE=langgraph``).

Runs one task through the same PM -> SWE -> QA flow as the legacy loop in
``core/pipeline.py``, but expresses the flow control as a compiled LangGraph
``StateGraph``. Side effects (events, tasks.yaml writes, deliverables, usage)
stay in the orchestrator's shared helpers; the graph only decides what runs
next. See ``specs/langgraph-pipeline/plan.md``.

With ``checkpointing.py`` and ``staffing_graph.py`` the only production modules that import ``langgraph``.
"""

from __future__ import annotations

import asyncio
import logging
import operator
import queue
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agents.custom_agent import parse_verdict
from agents.qa_agent import QAAgent
from core.deliverables import sequence_of
from core.execution.manifest import parse_manifest
from core.pipeline import EVENT_AGENT_PHASE, EVENT_AGENT_TOKEN, EVENT_RUN_EXECUTED, STATION_PM, STATION_QA, STATION_SWE
from core.token_pump import TokenPump
from models.lineup import DEFAULT_LINEUP, Lineup, Seat
from models.task import Status, Task

if TYPE_CHECKING:
    from core.pipeline import PipelineOrchestrator

logger = logging.getLogger(__name__)

# How often one run of a task may go on after a restart. A task that brings the backend down each time
# would otherwise be started, and billed, again without end (the container restarts by itself).
MAX_RESUMES = 3
# How long the execution station of a resumed task waits for a runner that is still starting.
RESUMED_RUNNER_WAIT_S = 60

# Marker for PipelineGraphRunner._drive: the graph already waits at an interrupt, so the first
# step is to wait for the decision, not to stream.
_AT_GATE = object()


# LangGraph 學習: StateGraph 的 state 是一個 TypedDict；每個 node 回傳「要更新的欄位」，
# LangGraph 把它合併進 state。只放可序列化的流程資料；live Task 放在 graph 外 (plan D3)。
class PipelineState(TypedDict, total=False):
    task_id: str  # key into PipelineGraphRunner._live_tasks (plan D3)
    approval: str  # task.approval.value, for the conditional edges
    pm_output: str | None
    swe_output: str | None
    qa_output: str | None
    qa_passed: bool
    approval_feedback: str | None  # reviewer note on reject; cleared once SWE succeeds
    rework_count: int  # mirror of task.rework_count (the real counter is _enter_rework)
    rework_reason: str | None  # failure reason if this rework exceeds the ceiling
    gate_station: str | None  # seat id (was Literal["swe", "qa"]; widened for custom seats)
    decision: Literal["approve", "reject"] | None
    decision_note: str
    # LangGraph 學習: reducer — 每個 node 回傳的清單會被「加」到既有值，而不是覆蓋
    deliverables: Annotated[list[str], operator.add]
    error: str | None  # station failure reason; a value routes to ``fail``
    outcome: Literal["done", "failed"] | None
    # -- custom lineups (plan 5.2; only added, never set by initial_state) --
    # LangGraph 學習: 自訂 reducer：merge_dicts 讓每個自訂 seat 只回傳 {自己的 id: 輸出}，
    # LangGraph 把它合併進既有的 dict，而不是整個覆蓋。
    outputs: Annotated[dict[str, str], merge_dicts]  # latest output of each custom seat
    check_passed: bool  # verdict of the custom check that just ran
    rework_target: str | None  # make seat the rework goes back to
    review_feedback: str | None  # the failing check's report; cleared once the target succeeds
    review_from: str | None  # the seat that wrote review_feedback
    # -- execution station (only set by a run seat) --
    run_passed: bool  # verdict of the run seat that just ran (kept apart from check_passed)
    run_attempts: Annotated[dict[str, int], merge_dicts]  # passes of each run seat in this task
    # -- several lines (plan 10.1): set only for a task on a line other than the default --
    pipeline_id: str
    # -- DB mode (Task 52): the highest deliverable number on disk when this run started --
    deliverable_base: int
    resumes: int  # how often this run went on after a restart (phase 2b, at most MAX_RESUMES)


PHASES_PER_SEAT = 3


def phase_text(
    phase: str,
    *,
    title: str = "",
    first: bool = False,
    upstream_count: int = 0,
    rework_note: str | None = None,
    llm_model: str = "",
    error: str | None = None,
    passed: bool | None = None,
    target_name: str = "",
    file_count: int | None = None,
    exec_text: str = "",
) -> str:
    """The one-line text of an ``agent:phase`` event (plan section 6.3)."""

    if phase == "intake":
        if file_count is not None:
            return f"收到 {file_count} 個檔案"
        if rework_note is not None:
            first_line = next((line.strip() for line in rework_note.splitlines() if line.strip()), "")
            return f"重做：{first_line[:30]}"
        if first:
            return f"讀任務：「{title}」"
        return f"收到 {upstream_count} 份上游產出"
    if phase == "thinking":
        return f"思考中…（{llm_model}）"
    if phase == "exec":
        return exec_text
    if phase == "output":
        return f"出錯了：{error[:30]}" if error else "交出成果，往下傳"
    if phase == "verdict":
        return "檢查通過" if passed else f"退件 → {target_name}"
    raise ValueError(f"unknown phase {phase!r}")


def merge_dicts(a: dict | None, b: dict | None) -> dict:
    """Reducer of ``outputs``: later keys win."""

    return {**(a or {}), **(b or {})}


def initial_state(task: Task) -> dict:
    """Graph input for ``task`` (before the ``intake`` node)."""

    return {
        "task_id": task.id,
        "approval": task.approval.value,
        "rework_count": task.rework_count,
        "deliverables": [],
        "approval_feedback": None,
        "qa_output": task.qa_output,
        "pm_output": None,
        "swe_output": None,
        "error": None,
        "outcome": None,
    }


# LangGraph 學習: 條件邊就是一個讀 state、回傳下一個 node 名稱的普通函式
def route_after_pm(state: PipelineState) -> str:
    if state.get("error"):
        return "fail"
    return "swe"


# LangGraph 學習: 條件邊就是一個讀 state、回傳下一個 node 名稱的普通函式
def route_after_swe(state: PipelineState) -> str:
    if state.get("error"):
        return "fail"
    if state["approval"] == "after_swe":
        return "gate_enter"
    return "qa"


# LangGraph 學習: 條件邊就是一個讀 state、回傳下一個 node 名稱的普通函式
def route_after_qa(state: PipelineState) -> str:
    if state.get("error"):
        return "fail"
    if not state.get("qa_passed"):
        return "rework"
    if state["approval"] == "after_qa":
        return "gate_enter"
    return "done"


# LangGraph 學習: 條件邊就是一個讀 state、回傳下一個 node 名稱的普通函式
def route_after_gate(state: PipelineState) -> str:
    """Where to go after ``gate_exit``: rework on reject, else onward."""

    if state.get("decision") == "reject":
        return "rework"
    if state.get("gate_station") == "swe":
        return "qa"
    return "done"


# LangGraph 學習: 條件邊就是一個讀 state、回傳下一個 node 名稱的普通函式
def route_after_rework(state: PipelineState):
    """Back to SWE, or END when ``_enter_rework`` already failed the task."""

    if state.get("outcome") == "failed":
        return END
    return "swe"


# -- routing for any lineup (plan section 5.3, D17) ------------------------------------------------
#
# The route_after_* functions above are the fixed three-station version, kept as the reference
# the factories below are tested against (tests/test_lineup_routing.py). The factories close over
# a lineup and a seat index and return ordinary routing functions; *_paths give the matching
# path maps (the possible targets, which is what the drawn graph shows).
#
# Approval gates on any lineup: ``after_swe`` = after the last make seat; ``after_qa`` = after the
# last check seat passed, or after the last seat when there is no check. A failed check sends the
# work back to the nearest make seat in front of it; a rejection at the gate sends it back to the
# gate seat if that is a make seat, else to the make seat in front of it.


# Seat kinds whose failure sends the work back to the make seat in front (the run seat counts as
# a reviewer; it is not a check for the ``after_qa`` gate, which only looks at ``check`` seats).
REJECTING_KINDS = ("check", "run")


def gate_seat_index(lineup: Lineup, approval: str) -> int | None:
    """Index of the seat after which ``approval`` pauses, or ``None`` for no gate."""

    kinds = [seat.kind for seat in lineup.seats]
    if approval == "after_swe":
        return max(i for i, kind in enumerate(kinds) if kind == "make")
    if approval == "after_qa":
        checks = [i for i, kind in enumerate(kinds) if kind == "check"]
        return checks[-1] if checks else len(kinds) - 1
    return None


def prev_maker(lineup: Lineup, index: int) -> str:
    """The rework target of seat ``index``: itself if it is a make seat, else the nearest make in front."""

    for i in range(index, -1, -1):
        if lineup.seats[i].kind == "make":
            return lineup.seats[i].id
    raise ValueError(f"no make seat at or before seat {index} of {lineup.ids}")


def _gate_indices(lineup: Lineup) -> list[int]:
    found = {gate_seat_index(lineup, "after_swe"), gate_seat_index(lineup, "after_qa")}
    return sorted(found)


def _after(lineup: Lineup, index: int) -> str:
    return lineup.ids[index + 1] if index + 1 < len(lineup.seats) else "done"


def _check_passed(seat: Seat, state: PipelineState) -> bool:
    # The built-in QA keeps its own flag (QAAgent.is_pass); custom checks use parse_verdict.
    if seat.kind == "run":
        return bool(state.get("run_passed"))
    if seat.builtin and seat.id == STATION_QA:
        return bool(state.get("qa_passed"))
    return bool(state.get("check_passed"))


def make_seat_router(lineup: Lineup, index: int):
    """Routing function for the conditional edges leaving seat ``index``."""

    seat = lineup.seats[index]
    after = _after(lineup, index)

    # LangGraph 學習: 路由函式可以由工廠在執行期產生：lineup 與 index 存在閉包裡，
    # 每個 seat 拿到自己的一個函式，所以同一套程式能接上任何編制。
    def route(state: PipelineState) -> str:
        if state.get("error"):
            return "fail"
        if seat.kind in REJECTING_KINDS and not _check_passed(seat, state):
            return "rework"
        if gate_seat_index(lineup, state["approval"]) == index:
            return "gate_enter"
        return after

    route.__name__ = f"route_after_{seat.id}"
    return route


def seat_paths(lineup: Lineup, index: int) -> list[str]:
    """Path map of seat ``index`` (for the default lineup exactly the old lists)."""

    gate = ["gate_enter"] if index in _gate_indices(lineup) else []
    if lineup.seats[index].kind in REJECTING_KINDS:
        return ["rework", *gate, _after(lineup, index), "fail"]
    return [_after(lineup, index), *gate, "fail"]


def make_gate_router(lineup: Lineup):
    """Routing function after ``gate_exit``: rework on reject, else the seat after the gate seat."""

    def route_after_gate_exit(state: PipelineState) -> str:
        if state.get("decision") == "reject":
            return "rework"
        return _after(lineup, lineup.index(state["gate_station"]))

    return route_after_gate_exit


def gate_paths(lineup: Lineup) -> list[str]:
    paths = ["rework"]
    for index in _gate_indices(lineup):
        if _after(lineup, index) not in paths:
            paths.append(_after(lineup, index))
    return paths


def _rework_targets(lineup: Lineup) -> list[str]:
    targets = {prev_maker(lineup, i) for i, seat in enumerate(lineup.seats) if seat.kind in REJECTING_KINDS}
    targets |= {prev_maker(lineup, i) for i in _gate_indices(lineup)}
    return [seat_id for seat_id in lineup.ids if seat_id in targets]


def make_rework_router(lineup: Lineup):
    """Routing function after ``rework``: END when the task failed, else the rework target."""

    fallback = _rework_targets(lineup)[0]

    def route_after_rework_node(state: PipelineState):
        if state.get("outcome") == "failed":
            return END
        # A checkpoint written before rework_target existed has none: the first target is the
        # only one the old three-station graph had (swe).
        return state.get("rework_target") or fallback

    return route_after_rework_node


def rework_paths(lineup: Lineup) -> list:
    return [*_rework_targets(lineup), END]


class PipelineGraphRunner:
    """Drives one task through the LangGraph pipeline graph.

    Nodes only decide flow and call the orchestrator's shared helpers
    (``_run_station``, ``_persist_deliverable``, ``_enter_rework`` ...), so the
    events, tasks.yaml writes and deliverables are produced by the very same
    code as the legacy engine.
    """

    def __init__(self, orch: PipelineOrchestrator, checkpointer=None) -> None:
        self._orch = orch
        # Live Task objects live outside the graph state (plan D3): agents
        # mutate them directly and checkpoints would only hold copies.
        self._live_tasks: dict[str, Task] = {}
        # LangGraph 學習: checkpointer 在每個 node 結束後把 state 存成 checkpoint；
        # interrupt() 和 Command(resume=...) 都靠它才能暫停與繼續。
        # 沒有注入時每個 runner 有自己的 InMemorySaver（程序結束就消失）；runtime 在
        # PIPELINE_CHECKPOINTER=postgres 時注入共用的 AsyncPostgresSaver（core/checkpointing.py，plan D7）。
        self._checkpointer = checkpointer if checkpointer is not None else InMemorySaver()
        # Compiled graphs by lineup signature (plan 5.1); _graph is the current lineup's.
        self._graphs: dict[tuple, object] = {}
        # Progress channel of a running run seat, by task id: the RunAgent's worker thread puts
        # command progress here and with_phases drains it on the event loop (thread-safe queue).
        self._progress: dict[str, queue.SimpleQueue] = {}
        # Token sink of the seat running for a task (plan D16, Task 31): with_phases registers a
        # TokenPump's sink here while a live listener is attached; the seat node hands it to
        # _run_station. Absent: the agent calls its LLM exactly as before.
        self._token_sinks: dict[str, object] = {}
        self._lineup = DEFAULT_LINEUP
        self._graph = self._compiled(DEFAULT_LINEUP)

    def compiled(self, lineup: Lineup):
        """The compiled graph of ``lineup`` (built once per signature; may raise)."""

        return self._compiled(lineup)

    def _compiled(self, lineup: Lineup):
        key = lineup.signature()
        if key not in self._graphs:
            # LangGraph 學習: compile() 把「定義」(StateGraph) 變成可執行的 graph。編制不同，
            # graph 的 node 與邊就不同，所以每種編制各 compile 一次並快取（只看 id 與 kind）。
            self._graphs[key] = build_lineup_graph(self, lineup).compile(checkpointer=self._checkpointer)
        return self._graphs[key]

    @property
    def lineup(self) -> Lineup:
        return self._lineup

    def use_lineup(self, lineup: Lineup) -> None:
        """Run tasks on ``lineup`` from now on (only while no task is running)."""

        if self._live_tasks:
            raise RuntimeError("can not switch lineups while a task is running")
        graph = self._compiled(lineup)  # may raise: then nothing has changed
        self._lineup = lineup
        self._graph = graph

    def use_checkpointer(self, checkpointer) -> None:
        """Re-compile the graph on ``checkpointer`` (only while no task is running)."""

        if self._live_tasks:
            raise RuntimeError("can not switch checkpointers while a task is running")
        # LangGraph 學習: checkpointer 是 compile() 時綁上去的，換 checkpointer 就要重新 compile；
        # graph 的結構（node 與邊）不變。
        self._checkpointer = checkpointer
        self._graphs = {}
        self._graph = self._compiled(self._lineup)

    def _task(self, state: PipelineState) -> Task:
        return self._live_tasks[state["task_id"]]

    def _token_kw(self, task: Task) -> dict:
        """``{"on_token": sink}`` while with_phases streams this task's seat, else nothing."""

        sink = self._token_sinks.get(task.id)
        return {} if sink is None else {"on_token": sink}

    @staticmethod
    def _sequence_kw(state: PipelineState) -> dict:
        """``{"sequence": n}`` for the seat's deliverable (Task 52), nothing in file mode.

        n follows the files this run has delivered up to the checkpoint the seat started from, so
        a seat that runs again after a restart gets the number it had and replaces its own files.
        """

        # LangGraph 學習: node 重做時拿到的 state 和第一次完全相同（都來自同一個 checkpoint），
        # 所以只用 state 算出來的東西（這裡是檔名序號）重做幾次都一樣——這就是讓副作用冪等的方法。
        # 若改看磁碟上現有的檔案，第一次寫的檔會讓序號往後跳，重做就多出一份。
        base = state.get("deliverable_base")
        if base is None:
            return {}
        return {"sequence": max([base, *map(sequence_of, state.get("deliverables") or [])]) + 1}

    # -- nodes ------------------------------------------------------------------
    # LangGraph 學習: node 是一個接收 state、回傳「state 更新」的函式；
    # 回傳的 dict 只含要改的欄位，其餘欄位不變。

    async def intake(self, state: PipelineState) -> dict:
        await self._orch._start_task(self._task(state))
        return {}

    def _custom_upstream(self, state: PipelineState, lineup: Lineup, seat_id: str) -> dict:
        """``{"<id>_output": ...}`` of the custom seats in front of ``seat_id`` (plan 5.1).

        Empty for the default lineup, so a built-in seat's context stays exactly the legacy one.
        """

        outputs = state.get("outputs") or {}
        return {
            f"{seat.id}_output": outputs[seat.id]
            for seat in lineup.seats[: lineup.index(seat_id)]
            if not seat.builtin and seat.kind != "run" and outputs.get(seat.id) is not None
        }

    async def pm(self, state: PipelineState, *, lineup: Lineup = DEFAULT_LINEUP) -> dict:
        task = self._task(state)
        context = self._custom_upstream(state, lineup, STATION_PM)
        sent_back_here = state.get("rework_target") == STATION_PM
        if sent_back_here:
            # Work sent back to PM (its only maker, plan 5.1): PM gets the non-empty feedback; the
            # default lineup never gets here, so PM's context there is unchanged.
            for key in ("approval_feedback", "review_feedback"):
                if state.get(key):
                    context[key] = state[key]
        result = await self._orch._run_station(STATION_PM, task, context=context or None, **self._token_kw(task))
        if not result.success:
            return {"error": result.error or "PM agent failed"}
        task.pm_output = result.output
        paths = await self._orch._persist_deliverable(task, STATION_PM, result.output, **self._sequence_kw(state))
        # PM holds the gate when it is the last make seat (after_swe) or the last seat with no
        # check (after_qa), plan D17: (pm, qa), (pm,).
        update = {"pm_output": result.output, "gate_station": STATION_PM, "deliverables": paths}
        if sent_back_here:  # the feedback that sent the work here has been used
            update.update(approval_feedback=None, review_feedback=None, review_from=None)
        return update

    async def swe(self, state: PipelineState, *, lineup: Lineup = DEFAULT_LINEUP) -> dict:
        task = self._task(state)
        context = self._orch._build_swe_context(task, state.get("approval_feedback"))
        context.update(self._custom_upstream(state, lineup, STATION_SWE))
        review = state.get("review_feedback") if state.get("rework_target") == STATION_SWE else None
        if review:
            # A custom check sent the work back: SWE gets its report too (plan 5.1).
            context["review_feedback"] = review
        result = await self._orch._run_station(STATION_SWE, task, context, **self._token_kw(task))
        if not result.success:
            return {"error": result.error or "SWE agent failed"}
        task.swe_output = result.output
        paths = await self._orch._persist_deliverable(task, STATION_SWE, result.output, **self._sequence_kw(state))
        update = {
            "swe_output": result.output,
            "approval_feedback": None,
            "gate_station": "swe",
            "deliverables": paths,
        }
        if review:
            update.update(review_feedback=None, review_from=None)
        return update

    async def qa(self, state: PipelineState, *, lineup: Lineup = DEFAULT_LINEUP) -> dict:
        task = self._task(state)
        context = {"swe_output": task.swe_output, "pm_output": task.pm_output}
        context.update(self._custom_upstream(state, lineup, STATION_QA))
        # The real execution results of the run seats in front of QA (plan E6); absent on the default
        # lineup. One run seat: its report as it is. Several (live-action-hud plan 10.2a E-c3): each
        # report under a heading naming its station, in seat order.
        outputs = state.get("outputs") or {}
        reports = [(seat, outputs[seat.id]) for seat in lineup.seats[: lineup.index(STATION_QA)]
                   if seat.kind == "run" and outputs.get(seat.id) is not None]
        if len(reports) == 1:
            context["execution_report"] = reports[0][1]
        elif reports:
            context["execution_report"] = "\n\n".join(
                f"## 執行站「{seat.display_name}」（{seat.id}）\n\n{report}" for seat, report in reports
            )
        result = await self._orch._run_station(STATION_QA, task, context, **self._token_kw(task))
        if not result.success:
            return {"error": result.error or "QA agent failed"}
        task.qa_output = result.output
        paths = await self._orch._persist_deliverable(task, STATION_QA, result.output, **self._sequence_kw(state))
        passed = QAAgent.is_pass(task.qa_output)
        update = {
            "qa_output": result.output,
            "qa_passed": passed,
            "gate_station": "qa",
            "deliverables": paths,
        }
        if not passed:
            update["rework_reason"] = f"QA still failing after {task.max_reworks} reworks"
            target = prev_maker(lineup, lineup.index(STATION_QA))
            update["rework_target"] = target
            if not lineup.seat(target).builtin:
                # Built-in SWE reads QA's report from the task (legacy); a custom maker gets it here.
                update.update(review_feedback=result.output, review_from=STATION_QA)
        return update

    def make_custom_seat(self, seat: Seat, lineup: Lineup):
        """The node of a custom seat (plan D17): runs its CustomAgent through _run_station."""

        index = lineup.index(seat.id)
        orch = self._orch

        def latest_output(other: Seat, state: PipelineState, task: Task) -> str | None:
            if other.builtin:
                return getattr(task, f"{other.id}_output", None)
            return (state.get("outputs") or {}).get(other.id)

        async def custom_seat(state: PipelineState) -> dict:
            task = self._task(state)
            context: dict = {
                "upstream": [(other.id, latest_output(other, state, task)) for other in lineup.seats[:index]]
            }
            sent_back_here = state.get("rework_target") == seat.id
            previous = (state.get("outputs") or {}).get(seat.id)
            if seat.kind == "check":
                if previous is not None and not parse_verdict(previous).passed:
                    # Looking again at work it rejected: the check sees its own earlier report.
                    context["feedback"] = (seat.id, previous)
                elif state.get("decision") == "reject":
                    # Looking again at work a human rejected at the gate: the check sees the note
                    # (plan 4.4), so a Mock check passes it and a reject costs one rework. A blank
                    # note still counts as rejection feedback, worded as a fixed sentence.
                    note = state.get("decision_note") or ""
                    context["reviewer_note"] = note if note.strip() else "（審核者沒有留下意見）"
            elif sent_back_here and state.get("review_feedback"):
                context["feedback"] = (state.get("review_from") or "", state["review_feedback"])
            elif sent_back_here and state.get("approval_feedback"):
                context["reviewer_note"] = state["approval_feedback"]
            result = await orch._run_station(seat.id, task, context, **self._token_kw(task))
            if not result.success:
                return {"error": result.error or f"{seat.id.upper()} agent failed"}
            paths = await orch._persist_deliverable(task, seat.id, result.output, **self._sequence_kw(state))
            update: dict = {"outputs": {seat.id: result.output}, "gate_station": seat.id, "deliverables": paths}
            if seat.kind == "make":
                if sent_back_here:  # the feedback that sent the work here has been used
                    update.update(approval_feedback=None, review_feedback=None, review_from=None)
                return update
            verdict = parse_verdict(result.output)
            update["check_passed"] = verdict.passed
            if not verdict.passed:
                update.update(
                    rework_target=prev_maker(lineup, index),
                    review_feedback=result.output,
                    review_from=seat.id,
                    rework_reason=f"{seat.id.upper()} still failing after {task.max_reworks} reworks",
                )
            return update

        custom_seat.__name__ = seat.id
        return custom_seat

    def _run_manifest(self, seat: Seat, lineup: Lineup, state: PipelineState, task: Task):
        """The files and suggested commands of the make seats in front of a run seat (latest outputs)."""

        index = lineup.index(seat.id)
        outputs = [
            self._seat_output(other, state, task) for other in lineup.seats[:index] if other.kind == "make"
        ]
        settings = getattr(self._orch._agents.get(seat.id), "settings", None)
        allow = list(settings.suggest_allow) if settings else []
        limit = settings.max_suggested if settings else 3
        return parse_manifest([o for o in outputs if o], allow, limit)

    def make_run_seat(self, seat: Seat, lineup: Lineup):
        """The node of an execution seat (plan E2): manifest -> sandbox run -> pass / rework / error."""

        index = lineup.index(seat.id)
        orch = self._orch

        async def run_seat(state: PipelineState) -> dict:
            task = self._task(state)
            context: dict = {"manifest": self._run_manifest(seat, lineup, state, task)}
            if task.id in orch._resuming:  # everything may have been restarted, the runner too
                context["wait_for_runner_s"] = RESUMED_RUNNER_WAIT_S
            channel = self._progress.get(task.id)
            if channel is not None:
                context["on_progress"] = lambda text, i, n: channel.put(text)
            result = await orch._run_station(seat.id, task, context)
            if not result.success:  # infrastructure error: fail the task, no rework (spec R1)
                return {"error": result.error or f"{seat.id.upper()} station failed"}
            meta = result.meta or {}
            passed = bool(meta.get("passed"))
            paths = await orch._persist_deliverable(
                task, seat.id, meta.get("report_full") or result.output, name_suffix="_report",
                **self._sequence_kw(state),
            )
            attempt = (state.get("run_attempts") or {}).get(seat.id, 0) + 1
            await orch._emit(EVENT_RUN_EXECUTED, {
                "task_id": task.id, "station": seat.id, "attempt": attempt, "passed": passed,
                "files": meta.get("files", 0), "rejected_paths": meta.get("rejected_paths", []),
                "commands": meta.get("commands", []), "report_path": paths[0] if paths else None,
            })
            update: dict = {
                "outputs": {seat.id: result.output},
                "run_attempts": {seat.id: attempt},
                "run_passed": passed,
                "gate_station": seat.id,
                "deliverables": paths,
            }
            if not passed:
                update.update(
                    rework_target=prev_maker(lineup, index),
                    review_feedback=meta.get("feedback") or result.output,
                    review_from=seat.id,
                    rework_reason=f"{seat.id.upper()} still failing after {task.max_reworks} reworks",
                )
            return update

        run_seat.__name__ = seat.id
        return run_seat

    def _seat_output(self, seat: Seat, state: PipelineState, task: Task) -> str | None:
        if seat.builtin:
            return getattr(task, f"{seat.id}_output", None)
        return (state.get("outputs") or {}).get(seat.id)

    def _intake_text(self, seat: Seat, state: PipelineState, task: Task, lineup: Lineup | None = None) -> str:
        if task.rework_count > 0 and state.get("rework_target") == seat.id:
            failed_qa = state.get("qa_output") if not state.get("qa_passed") else None
            note = state.get("review_feedback") or state.get("approval_feedback") or failed_qa or ""
            return phase_text("intake", rework_note=note)
        lineup = lineup or self._lineup
        index = lineup.index(seat.id)
        if index == 0:
            return phase_text("intake", title=task.title, first=True)
        count = sum(1 for other in lineup.seats[:index] if self._seat_output(other, state, task) is not None)
        return phase_text("intake", upstream_count=count)

    def _display_name(self, seat_id: str | None, lineup: Lineup | None = None) -> str:
        try:
            return (lineup or self._lineup).seat(seat_id).display_name
        except KeyError:
            return seat_id or ""

    def _with_run_phases(self, node, seat: Seat, lineup: Lineup):
        """Phases of a run seat: intake (files received), exec (one event per command), verdict."""

        runner = self

        async def phased(state: PipelineState) -> dict:
            writer = get_stream_writer()
            task = runner._task(state)

            def emit(step: int, phase: str, text: str, passed=None, rework_target=None) -> None:
                writer({"event": EVENT_AGENT_PHASE, "data": {
                    "task_id": task.id, "station": seat.id, "step": step, "of": PHASES_PER_SEAT,
                    "phase": phase, "text": text, "passed": passed, "rework_target": rework_target,
                }})

            files = len(runner._run_manifest(seat, lineup, state, task).files)
            emit(1, "intake", phase_text("intake", file_count=files))
            emit(2, "exec", phase_text("exec", exec_text="準備沙盒…"))
            channel: queue.SimpleQueue = queue.SimpleQueue()
            runner._progress[task.id] = channel

            def drain() -> None:
                while True:
                    try:
                        text = channel.get_nowait()
                    except queue.Empty:
                        return
                    emit(2, "exec", phase_text("exec", exec_text=text))

            node_task = asyncio.ensure_future(node(state))
            try:
                while True:
                    done, _ = await asyncio.wait({node_task}, timeout=0.05)
                    drain()
                    if done:
                        break
            finally:
                runner._progress.pop(task.id, None)
                if not node_task.done():
                    node_task.cancel()
            update = node_task.result()
            if update.get("error"):
                emit(3, "output", phase_text("output", error=update["error"]))
            else:
                passed = bool(update.get("run_passed"))
                target = None if passed else update.get("rework_target")
                emit(3, "verdict", phase_text("verdict", passed=passed,
                                             target_name=runner._display_name(target, lineup)),
                     passed=passed, rework_target=target)
            return update

        phased.__name__ = seat.id
        return phased

    def with_phases(self, node, seat: Seat, lineup: Lineup | None = None):
        """Wrap a seat node so it reports three ``agent:phase`` events (plan D16).

        intake and thinking before the agent runs; output (make seat, or any error) or verdict
        (check seat) after. The events go to the live channel only: the driver forwards the
        custom stream to ``on_live_event``. Without a live listener the driver streams only
        "updates" and the writer does nothing, so ``on_event`` is untouched either way (AC13).
        """

        if seat.kind == "run":
            return self._with_run_phases(node, seat, lineup or self._lineup)
        runner = self

        async def phased(state: PipelineState) -> dict:
            # LangGraph 學習: get_stream_writer() 取得這次執行的 custom stream writer（從 contextvar
            # 讀出，所以要在 node 執行中呼叫）。寫進去的東西會以 ("custom", payload) 出現在
            # astream(stream_mode=[..., "custom"]) 裡；stream_mode 沒有 "custom" 時 writer 是什麼都不做的函式。
            writer = get_stream_writer()
            task = runner._task(state)

            def emit(step: int, phase: str, text: str, passed=None, rework_target=None) -> None:
                writer({"event": EVENT_AGENT_PHASE, "data": {
                    "task_id": task.id, "station": seat.id, "step": step, "of": PHASES_PER_SEAT,
                    "phase": phase, "text": text, "passed": passed, "rework_target": rework_target,
                }})

            agent = runner._orch._agents.get(seat.id)
            model = getattr(getattr(agent, "llm_client", None), "model", None) or getattr(
                getattr(agent, "config", None), "llm_model", "")
            emit(1, "intake", runner._intake_text(seat, state, task, lineup))
            emit(2, "thinking", phase_text("thinking", llm_model=model))
            if runner._orch.has_live_listener and runner._orch.stream_tokens:
                update = await runner._pumped(node, state, task, seat, writer)
            else:
                update = await node(state)
            if update.get("error"):
                emit(3, "output", phase_text("output", error=update["error"]))
            elif seat.kind == "check":
                flag = "qa_passed" if seat.builtin and seat.id == STATION_QA else "check_passed"
                passed = bool(update.get(flag))
                target = None if passed else update.get("rework_target")
                emit(3, "verdict", phase_text("verdict", passed=passed,
                                             target_name=runner._display_name(target, lineup)),
                     passed=passed, rework_target=target)
            else:
                emit(3, "output", phase_text("output"))
            return update

        phased.__name__ = seat.id
        return phased

    async def _pumped(self, node, state: PipelineState, task: Task, seat: Seat, writer) -> dict:
        """Run a seat node while its agent streams: ``agent:token`` events to the custom stream.

        The agent's thread fills the pump through its sink; here, on the event loop, the pump is
        drained every 50 ms (it throttles to 500 ms / 160 characters itself) and its events are
        written; the final one once the node is done, before the seat's last ``agent:phase``.
        """

        pump = TokenPump(task.id, seat.id)
        self._token_sinks[task.id] = pump.sink

        def write(events: list[dict]) -> None:
            for data in events:
                writer({"event": EVENT_AGENT_TOKEN, "data": data})

        node_task = asyncio.ensure_future(node(state))
        try:
            while True:
                done, _ = await asyncio.wait({node_task}, timeout=0.05)
                write(pump.drain())
                if done:
                    break
        finally:
            self._token_sinks.pop(task.id, None)
            if not node_task.done():
                node_task.cancel()
        update = node_task.result()
        write(pump.drain(final=True))
        return update

    async def gate_enter(self, state: PipelineState) -> dict:
        await self._orch._gate_enter(self._task(state), state["gate_station"])
        return {}

    async def gate_wait(self, state: PipelineState) -> dict:
        # Rule I1 (plan §8): this node re-runs from its first line when the graph
        # resumes, so NOTHING before interrupt() may have a side effect: no events,
        # no tasks.yaml writes, no deliverables, no agent calls, no counters, no
        # live Task changes, no gate registration. Read state, interrupt, return.
        #
        # LangGraph 學習: interrupt(value) 第一次執行時暫停 graph（value 會出現在
        # snapshot.interrupts）；resume 後這個 node 從頭重跑，interrupt() 直接回傳
        # Command(resume=...) 給的值。
        answer = interrupt(
            {"task_id": state["task_id"], "station": state["gate_station"]}
        )
        return {"decision": answer["decision"], "decision_note": answer["note"]}

    async def gate_exit(self, state: PipelineState, *, lineup: Lineup = DEFAULT_LINEUP) -> dict:
        station = state["gate_station"]
        decision = state["decision"]
        note = state["decision_note"]
        await self._orch._gate_exit(self._task(state), station, decision, note)
        if decision == "reject":
            return {
                "rework_reason": f"Rejected at approval gate (after {station.upper()})",
                "approval_feedback": note,
                "rework_target": prev_maker(lineup, lineup.index(station)),
            }
        return {}

    async def rework(self, state: PipelineState) -> dict:
        task = self._task(state)
        # The rework event names the seat the work goes back to (swe on the default lineup;
        # a checkpoint from before custom lineups has no rework_target and meant swe).
        station = state.get("rework_target") or STATION_SWE
        failed = await self._orch._enter_rework(task, state["rework_reason"], station=station)
        update: dict = {"rework_count": task.rework_count}
        if failed is not None:
            # _enter_rework already failed the task (ceiling exceeded).
            update["outcome"] = "failed"
        return update

    async def done(self, state: PipelineState) -> dict:
        await self._orch._complete_task(self._task(state), state["deliverables"])
        return {"outcome": "done"}

    async def fail(self, state: PipelineState) -> dict:
        await self._orch._fail_task(self._task(state), state["error"])
        return {"outcome": "failed"}

    # -- driver -----------------------------------------------------------------

    def _config(self, task: Task, lineup: Lineup | None = None) -> dict:
        # LangGraph 學習: thread_id 把同一個任務的所有 checkpoint 串在一起。它只由專案與任務 id
        # 組成、不含程序或時間，所以後端重啟後用同一個 thread_id 就能在 Postgres 找回同一條執行。
        return {
            "configurable": {"thread_id": f"{self._orch.project_id}:{task.id}"},
            # Each rework lap passes through at most ~9 nodes plus the seats (plan D9, 5.1);
            # the default lineup keeps 20 + 12 * (r + 1).
            "recursion_limit": 20 + max(12, len((lineup or self._lineup).seats) + 9) * (task.max_reworks + 1),
        }

    async def _gate_checkpoint(self, task: Task, graph=None):
        """The task's latest checkpoint if its graph waits at the gate, else ``None``.

        Waiting means the next node is ``gate_wait``: either inside it (interrupt() was reached,
        ``interrupts`` is set) or right before it (the process stopped after ``gate_enter`` was
        checkpointed but before gate_wait ran; it has no side effects, rule I1, so running it
        again is safe). One more case counts, only for a task stored as ``awaiting_approval``:
        the next node is ``gate_enter`` itself. The status is written inside gate_enter, so the
        process stopped while gate_enter was running, after that write and before its checkpoint;
        :meth:`_resume_at_gate` then marks gate_enter done instead of running it again. That
        includes a stop after gate_enter's pending writes were stored but before the step's
        checkpoint: ``next`` then leaves gate_enter out (it already has writes), so the pending
        task is looked up in ``tasks`` instead.
        """

        # LangGraph 學習: aget_state(config) 讀這個 thread 最新的 checkpoint（StateSnapshot）：
        # .values 是當時的 state、.next 是接下來要跑的 node、.interrupts 是停住時 interrupt(value)
        # 帶出來的值。重啟後就靠它判斷「這條 thread 停在閘門（要 resume）還是要重來」。
        snapshot = await (graph or self._graph).aget_state(self._config(task))
        if "gate_wait" in snapshot.next:
            return snapshot
        # LangGraph 學習: snapshot.next 不含「已經有 pending writes」的 task（node 跑完、writes 已存，
        # 但這一步的 checkpoint 還沒存）；snapshot.tasks 才是這一步所有的 task（含已有 writes 的）。
        # 所以 gate_enter 跑完就被關掉時，next 是空的，要看 tasks 才知道停在 gate_enter。
        pending = {t.name for t in snapshot.tasks}
        if "gate_enter" in pending and task.status is Status.AWAITING_APPROVAL:
            return snapshot
        return None

    async def gate_line(self, task: Task, lines: Mapping[str, Lineup], default: str) -> Lineup | None:
        """The line ``task`` was running on, as its checkpoint says (plan 10.1).

        A checkpoint with no ``pipeline_id`` (the default line, or one from before several lines)
        means ``default``. ``None`` when that line is gone.
        """

        # LangGraph 學習: aget_state 的 .values 只是 channel 的值，用哪個 graph 讀都一樣；
        # .next／.tasks 才要用同一個 graph，所以先讀出線，再用那條線的 graph 判斷是否停在閘門。
        snapshot = await self._graph.aget_state(self._config(task))
        return lines.get((snapshot.values or {}).get("pipeline_id") or default)

    async def gate_pipeline_id(self, task: Task) -> str | None:
        """The line kept in ``task``'s checkpoint, or ``None`` (none, or a checkpoint from before lines)."""

        snapshot = await self._graph.aget_state(self._config(task))
        return (snapshot.values or {}).get("pipeline_id")

    async def restore_gate(self, task: Task, lineup: Lineup | None = None) -> str | None:
        """Restart recovery: if ``task`` waits at its gate, put its outputs back on it.

        ``lineup`` is the task's line when it is not the default one. Returns the gate's station,
        or ``None`` when the checkpointer holds no waiting gate.
        """

        snapshot = await self._gate_checkpoint(task, None if lineup is None else self._compiled(lineup))
        if snapshot is None:
            return None
        values = snapshot.values
        task.pm_output = values.get("pm_output")
        task.swe_output = values.get("swe_output")
        task.qa_output = values.get("qa_output")
        task.rework_count = values.get("rework_count", task.rework_count)
        if snapshot.interrupts:
            return snapshot.interrupts[0].value["station"]
        return values.get("gate_station")

    async def restore_seat(
        self, task: Task, lineup: Lineup | None = None, since: datetime | None = None
    ) -> tuple[str, bool] | None:
        """Restart recovery (phase 2b): the station ``task`` was in, with its outputs back on it.

        Returns ``(seat id, must it run again)``. ``None`` unless the checkpoint's one pending node is
        a seat of the line: the other nodes write statuses or events of their own, and half of that
        may be done. An execution seat runs again in a new sandbox, from the files in the checkpoint.
        Left out: a run that already went on ``MAX_RESUMES`` times, and a checkpoint from before ``since`` (the start of the task's
        open run): another engine or checkpointer ran the task in between and left it behind.
        """

        graph = self._graph if lineup is None else self._compiled(lineup)
        snapshot = await graph.aget_state(self._config(task))
        # LangGraph 學習: 重啟後怎麼知道停在哪一站？node 要跑完才有新的 checkpoint，所以被打斷的
        # node 沒有留下任何更新，最新的 checkpoint 仍停在它「之前」，.tasks 就是它。
        # .next 只列還沒有結果的：在 .tasks 但不在 .next，表示 node 已跑完、結果存成 pending writes，
        # 只差這一步的 checkpoint，續跑時 LangGraph 直接套用它，不會重跑。
        pending = [t.name for t in snapshot.tasks]
        if len(pending) != 1 or pending[0] not in (lineup or self._lineup).ids:
            return None
        station = pending[0]
        again = station in snapshot.next
        values = snapshot.values
        if again and values.get("resumes", 0) >= MAX_RESUMES:
            logger.warning("Task %s was interrupted again after going on %d times; not resuming it",
                           task.id, MAX_RESUMES)
            return None
        # LangGraph 學習: StateSnapshot.created_at 是這個 checkpoint 寫入的時間（ISO 字串、UTC）。
        if since is not None and snapshot.created_at is not None:
            created = datetime.fromisoformat(snapshot.created_at).astimezone().replace(tzinfo=None)
            if created < since:
                logger.warning("The checkpoint of task %s is older than its run; not resuming it", task.id)
                return None
        task.pm_output = values.get("pm_output")
        task.swe_output = values.get("swe_output")
        task.qa_output = values.get("qa_output")
        task.rework_count = values.get("rework_count", task.rework_count)
        return station, again

    async def run(self, task: Task, lineup: Lineup | None = None) -> Task:
        """Run ``task`` to the end on ``lineup`` (another line's), else on the runner's own lineup."""

        graph = self._graph if lineup is None else self._compiled(lineup)
        config = self._config(task, lineup)
        thread_id = config["configurable"]["thread_id"]
        # LangGraph 學習: 開頭先看這個 thread 的 checkpoint：停在閘門 → 不刪、從閘門接著跑
        # （重啟恢復，plan D7）；其他情況（沒有、已跑完、半途中斷）→ 刪掉後全新執行，
        # 否則同一個 thread_id 會從舊 checkpoint 接續 (plan D6)。
        if await self._gate_checkpoint(task, graph) is not None:
            return await self._resume_at_gate(task, config, graph, lineup)
        if task.id in self._orch._resuming:
            # LangGraph 學習: astream(None, config) = 「沒有新輸入，從最新的 checkpoint 接著跑」：
            # 已完成的 node（PM）不重跑，被打斷的那個從第一行重做。和閘門恢復的差別：閘門是 node
            # 自己呼叫 interrupt() 停住、在等一個值，要用 Command(resume=值) 回答；這裡是程序被關掉，
            # 沒有人在等值，給 None 即可。能這樣做靠 durability="sync"（見 _drive）：每一步的
            # checkpoint 寫進 DB 才往下走，所以重啟後最多重做一站。
            logger.info("Resuming task %s in the middle of the line (thread %s)", task.id, thread_id)
            snapshot = await graph.aget_state(config)
            if snapshot.next:  # a station runs again: count it before it can bring the process down
                # LangGraph 學習: aupdate_state 不給 as_node 時，當作「最後更新 state 的那個 node」
                # 回傳了這些值，接著重走它的邊；路由函式只看 state，所以下一站不變。計數存在
                # checkpoint 裡，程序再被砍掉也還在。
                await graph.aupdate_state(config, {"resumes": snapshot.values.get("resumes", 0) + 1})
            return await self._drive(task, config, None, graph)
        await self._checkpointer.adelete_thread(thread_id)
        state = initial_state(task)
        base = await self._orch.deliverable_base(task)
        if base is not None:
            state["deliverable_base"] = base
        # The task's line, read back by gate_line after a restart (plan 10.1, 10.2).
        state["pipeline_id"] = (lineup or self._lineup).pipeline_id
        return await self._drive(task, config, state, graph)

    async def _resume_at_gate(self, task: Task, config: dict, graph=None, lineup: Lineup | None = None) -> Task:
        graph = graph or self._graph
        snapshot = await self._gate_checkpoint(task, graph)
        # The wait event stays registered after a decision arrives (only _gate_wait clears it), so
        # a restored gate that was already approved before the worker got here is not replaced.
        if task.id not in self._orch._gate_events:
            # Not restored by the runtime: rebuild what restore_gate would have.
            station = await self.restore_gate(task, lineup)
            self._orch._gate_register(task, station)
        logger.info("Resuming task %s at its approval gate (thread %s)",
                    task.id, config["configurable"]["thread_id"])
        if snapshot.interrupts:
            return await self._drive(task, config, _AT_GATE, graph)
        # gate_enter has not finished: mark it done without running it. If it finished and only its
        # step checkpoint is missing (not in next, its writes are stored), astream(None) below
        # applies those stored writes without re-running it, so no aupdate_state then.
        if "gate_enter" in snapshot.next:
            # LangGraph 學習: aupdate_state(config, values, as_node=X) 寫一個新 checkpoint，
            # 當作 node X 已經執行完並回傳了 values；next 於是變成 X 的下一站。這裡用來標記
            # gate_enter「已完成」：它的副作用（狀態、閘門事件）在舊程序已做過，不能再做一次。
            await graph.aupdate_state(config, None, as_node="gate_enter")
        # LangGraph 學習: astream(None, config) 不給新輸入，從 checkpoint 的 next（gate_wait）
        # 接著跑；gate_wait 一進去就 interrupt()，於是又停在閘門等決定。
        return await self._drive(task, config, None, graph)

    async def _drive(self, task: Task, config: dict, graph_input, graph=None) -> Task:
        """Stream the graph to END, answering every gate with the human decision."""

        graph = graph or self._graph
        thread_id = config["configurable"]["thread_id"]
        self._live_tasks[task.id] = task
        try:
            while True:
                if graph_input is not _AT_GATE:
                    # LangGraph 學習: astream(stream_mode="updates") 每個 node 結束
                    # 送出一個 {node 名稱: 該 node 回傳的更新}；這裡只拿來 debug log。
                    # LangGraph 學習: durability 決定 checkpoint 何時寫入。預設 "async" 在下一步執行時
                    # 於背景寫入；程序在那之間被關掉（cancel 時 LangGraph 的收尾工作是脫離出去的），
                    # 剛寫完 gate_enter 的 checkpoint 就可能遺失，重啟後閘門找不回來（Task 14 的
                    # 整合測試在負載下實際遇到）。"sync" 每一步都等 checkpoint 寫進 DB 才往下走，
                    # 代價是每個 node 多一次 DB 往返（幾毫秒，和 LLM 呼叫相比可忽略）。
                    # "exit" 只在整個 graph 結束時才寫，閘門就無法跨重啟。
                    # durability="sync": wait for each checkpoint to be stored before the next step,
                    # so a shutdown right after the gate is reached cannot lose the gate checkpoint.
                    # LangGraph 學習: stream_mode 給清單時，每個 chunk 變成 (mode, payload) 的 tuple；
                    # "custom" 是 node 用 get_stream_writer() 寫出來的東西（這裡是 agent:phase），
                    # 轉到 live 通道。沒有 live 監聽者時只要 "updates"（writer 便不做事）。
                    live = self._orch.has_live_listener
                    modes = ["updates", "custom"] if live else "updates"
                    async for chunk in graph.astream(
                        graph_input, config, stream_mode=modes, durability="sync"
                    ):
                        if live:
                            mode, chunk = chunk
                            if mode == "custom":
                                await self._orch._emit_live(chunk["event"], chunk["data"])
                                continue
                        logger.debug("graph %s update: %s", thread_id, chunk)
                    snapshot = await graph.aget_state(config)
                    if not snapshot.next:  # reached END
                        break
                # Stopped at an interrupt: wait for the human decision on the
                # event loop, then resume (plan D4).
                decision, note = await self._orch._gate_wait(task)
                # LangGraph 學習: Command(resume=...) 讓 gate_wait 從頭重跑，
                # 這次 interrupt() 直接回傳 resume 的值。跨重啟也一樣：新程序用同一個
                # thread_id 送 Command(resume=...)，gate_wait 從頭重跑（所以規則 I1 照樣成立）。
                graph_input = Command(resume={"decision": decision, "note": note})
            await self._checkpointer.adelete_thread(thread_id)
            return task
        finally:
            self._live_tasks.pop(task.id, None)
            # If the run is cancelled or fails anywhere between gate_enter and
            # _gate_wait (T5), no one else clears the gate registration, nor a
            # decision that arrived but was never consumed. A no-op otherwise.
            self._orch._discard_gate(task.id)


def _bind_lineup(method, lineup: Lineup):
    """``method(state, lineup=lineup)`` as a plain async node function."""

    async def node(state: PipelineState) -> dict:
        return await method(state, lineup=lineup)

    node.__name__ = method.__name__
    return node


def build_lineup_graph(runner: PipelineGraphRunner, lineup: Lineup) -> StateGraph:
    """Assemble the (uncompiled) pipeline graph of ``lineup`` around ``runner``'s nodes.

    Built-in seats use the runner's own node methods (only given the lineup so they can add the
    outputs of custom seats in front of them); custom seats get a CustomAgent node. For the
    default lineup the nodes and edges are exactly the original three-station graph (the golden
    mermaid in tests/fixtures/pipeline_graph_default.mmd).
    """

    # LangGraph 學習: StateGraph(PipelineState) 宣告 state 的形狀；node 與邊都掛在它上面。
    graph = StateGraph(PipelineState)
    graph.add_node("intake", runner.intake)
    # LangGraph 學習: node 可以在迴圈裡動態加入：graph 的形狀由資料（編制）決定，
    # 不必寫死在程式裡。node 名稱就是 seat id（不可含 LangGraph 保留的 ":"、"|"，見 models/lineup.py）。
    for seat in lineup.seats:
        if seat.builtin:
            node = _bind_lineup(getattr(runner, seat.id), lineup)
        elif seat.kind == "run":
            node = runner.make_run_seat(seat, lineup)
        else:
            node = runner.make_custom_seat(seat, lineup)
        graph.add_node(seat.id, runner.with_phases(node, seat, lineup))
    graph.add_node("gate_enter", runner.gate_enter)
    graph.add_node("gate_wait", runner.gate_wait)
    graph.add_node("gate_exit", _bind_lineup(runner.gate_exit, lineup))
    graph.add_node("rework", runner.rework)
    graph.add_node("done", runner.done)
    graph.add_node("fail", runner.fail)

    # LangGraph 學習: 固定邊 add_edge 一定走；條件邊 add_conditional_edges 由 routing 函式決定。
    graph.add_edge(START, "intake")
    graph.add_edge("intake", lineup.seats[0].id)
    for index, seat in enumerate(lineup.seats):
        graph.add_conditional_edges(seat.id, make_seat_router(lineup, index), seat_paths(lineup, index))
    graph.add_edge("gate_enter", "gate_wait")
    # LangGraph 學習: gate_wait 內的 interrupt() 讓 graph 在這裡暫停；
    # 用 Command(resume=...) 繼續後才會走到 gate_exit。
    graph.add_edge("gate_wait", "gate_exit")
    graph.add_conditional_edges("gate_exit", make_gate_router(lineup), gate_paths(lineup))
    graph.add_conditional_edges("rework", make_rework_router(lineup), rework_paths(lineup))
    graph.add_edge("done", END)
    graph.add_edge("fail", END)
    return graph


def build_graph(runner: PipelineGraphRunner) -> StateGraph:
    """The default three-station graph (``build_lineup_graph`` of ``DEFAULT_LINEUP``)."""

    return build_lineup_graph(runner, DEFAULT_LINEUP)
