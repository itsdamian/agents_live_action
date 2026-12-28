"""A task stopped inside a station goes on from that station after a restart (plan section 12,
phase 2b; Task 53).

The stations before it do not run again; the interrupted one does (and is billed again), its files
replace the ones it may have written already, and the history stays one run, with the repeated step
marked. What cannot be resumed is still marked failed.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime

import pytest

import config
from core.llm_client import MockLLMClient
from core.pipeline_graph import MAX_RESUMES, PipelineGraphRunner, initial_state
from core.runtime import REASON_INTERRUPTED
from core.stores.memory import InMemoryRunRepository
from core.task_history import NOTE_REDONE, HistoryRecorder, TrackerUsage
from core.usage_tracker import UsageTracker
from models.lineup import DEFAULT_LINEUP, Lineup, Seat
from models.task import Status
from tests.pipeline_harness import QA_FAIL_REPORT, deliverable_names, make_orchestrator, make_project, make_task
from tests.test_gate_restart import PROJECT, TASK, World, _status, _until, _wait_status, _write_project

pytestmark = pytest.mark.skipif(config.get_pipeline_engine() != "langgraph", reason="needs the graph engine")


class Calls:
    """Counts the LLM calls per agent and holds the n-th call of one agent until released."""

    def __init__(self, monkeypatch) -> None:
        self.count: dict[str, int] = {}
        self.prompts: dict[str, list[str]] = {}
        self.hold: tuple[str, int] | None = None
        self.answers: dict[tuple[str, int], str] = {}
        self.reached, self.release = threading.Event(), threading.Event()
        original = MockLLMClient.call
        calls = self

        def call(self, prompt, system_prompt=None):
            n = calls.count[self.name] = calls.count.get(self.name, 0) + 1
            calls.prompts.setdefault(self.name, []).append(prompt)
            if calls.hold == (self.name, n):
                calls.reached.set()
                calls.release.wait(20)
            answer = original(self, prompt, system_prompt)
            return calls.answers.get((self.name, n), answer)

        monkeypatch.setattr(MockLLMClient, "call", call)


@pytest.fixture
def calls(monkeypatch):
    c = Calls(monkeypatch)
    yield c
    c.release.set()


async def _finish(world: World, status: Status = Status.DONE):
    """The second process: start, wait for the end, stop. Returns its events."""

    runtime, events = world.runtime()
    await runtime.startup()
    try:
        await _wait_status(world, status)
        await asyncio.sleep(0.05)
    finally:
        await runtime.shutdown()
    return events


async def _history(world: World):
    runs = await world.runs.list_runs(PROJECT, TASK)
    return runs, [(s.kind, s.station, s.status, s.note) for s in await world.runs.list_steps(runs[0].id)]


async def _reference_files(root) -> list[str]:
    world = World(root)
    project = _write_project(root, "none")
    await _finish(world)
    return deliverable_names(project, TASK)


def _stations(events, status):
    return [d["station"] for name, d in events if name == "station:update" and d["status"] == status]


async def _kill_during(world: World, calls: Calls, agent: str, n: int = 1) -> None:
    calls.hold = (agent, n)
    runtime, _ = world.runtime()
    await runtime.startup()
    await _until(calls.reached.is_set)
    await runtime.shutdown()
    calls.release.set()  # the old process' thread ends; nobody listens to it any more
    calls.hold = None
    assert await _status(world) is Status.IN_PROGRESS


def test_stopped_in_the_middle_of_swe_only_swe_runs_again(tmp_path, calls):
    async def scenario():
        files = await _reference_files(tmp_path / "ref")
        calls.count.clear()
        world = World(tmp_path / "run")
        project = _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent")
        events = await _finish(world)

        assert calls.count == {"PM_agent": 1, "SWE_agent": 2, "QA_agent": 1}
        assert "task:created" not in [name for name, _ in events]
        assert _stations(events, "working") == ["swe", "qa"]
        assert deliverable_names(project, TASK) == files
        runs, steps = await _history(world)
        assert [r.outcome for r in runs] == ["done"]  # still one run
        assert steps == [("station", "pm", "done", None), ("station", "swe", "done", NOTE_REDONE),
                         ("station", "qa", "done", None)]
        # A later restart finds nothing to go on with.
        assert _stations(await _finish(world), "working") == []

    asyncio.run(scenario())


def test_stopped_after_swe_wrote_its_files_they_are_replaced_and_both_passes_are_billed(tmp_path, calls):
    async def scenario():
        files = await _reference_files(tmp_path / "ref")
        calls.count.clear()
        world = World(tmp_path / "run")
        project = _write_project(world.root, "none")
        runtime, _ = world.runtime()
        await runtime.startup()
        orch = runtime.orchestrators[PROJECT]
        orch = getattr(orch, "default", orch)
        original, written = orch._persist_deliverable, asyncio.Event()

        async def persist_then_hang(task, station, *args, **kwargs):
            paths = await original(task, station, *args, **kwargs)
            if station == "swe":
                written.set()
                await asyncio.Event().wait()
            return paths

        orch._persist_deliverable = persist_then_hang
        await asyncio.wait_for(written.wait(), 10)
        await runtime.shutdown()
        assert "02_SWE_agent.md" in deliverable_names(project, TASK)

        await _finish(world)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 2, "QA_agent": 1}
        assert deliverable_names(project, TASK) == files  # nothing twice
        runs, steps = await _history(world)
        assert len(runs) == 1
        assert [s for s in steps if s[1] == "swe"] == [("station", "swe", "done", None),
                                                       ("station", "swe", "done", NOTE_REDONE)]
        records = world.usage.list_records(PROJECT)
        assert len(records) == 4  # PM, SWE twice, QA
        assert runs[0].input_tokens == sum(r.input_tokens for r in records) > 0

    asyncio.run(scenario())


def test_an_answer_that_only_lacks_its_checkpoint_is_not_asked_for_again(tmp_path, calls):
    """SWE finished and its writes are stored, but the process stopped before the step's checkpoint."""

    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        saver, stored = world.saver, asyncio.Event()
        put, put_writes = saver.aput, saver.aput_writes

        async def aput_writes(cfg, writes, *args, **kwargs):
            result = await put_writes(cfg, writes, *args, **kwargs)
            if any(channel == "swe_output" and value for channel, value in writes):
                stored.set()
            return result

        async def aput(*args, **kwargs):
            if stored.is_set():
                await asyncio.Event().wait()
            return await put(*args, **kwargs)

        saver.aput, saver.aput_writes = aput, aput_writes
        runtime, _ = world.runtime()
        await runtime.startup()
        await asyncio.wait_for(stored.wait(), 10)
        await asyncio.sleep(0.05)
        await runtime.shutdown()
        saver.aput, saver.aput_writes = put, put_writes

        events = await _finish(world)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 1, "QA_agent": 1}
        assert _stations(events, "working") == ["qa"]
        _, steps = await _history(world)
        assert NOTE_REDONE not in [s[3] for s in steps]

    asyncio.run(scenario())


def test_stopped_in_a_rework_the_count_and_the_feedback_are_kept(tmp_path, calls):
    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        calls.answers[("QA_agent", 1)] = QA_FAIL_REPORT
        await _kill_during(world, calls, "SWE_agent", n=2)
        await _finish(world)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 3, "QA_agent": 2}
        assert calls.prompts["SWE_agent"][2] == calls.prompts["SWE_agent"][1]  # asked exactly the same
        assert (await world.tasks.get(PROJECT, TASK)).rework_count == 1
        runs, _ = await _history(world)
        assert [(r.outcome, r.rework_count) for r in runs] == [("done", 1)]

    asyncio.run(scenario())


def test_a_second_restart_in_the_same_station_resumes_again(tmp_path, calls):
    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent", n=1)
        calls.reached.clear()
        calls.release.clear()
        await _kill_during(world, calls, "SWE_agent", n=2)
        await _finish(world)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 3, "QA_agent": 1}

    asyncio.run(scenario())


def test_without_the_checkpoint_the_task_fails_as_before(tmp_path, calls):
    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent")
        await world.saver.adelete_thread(f"{PROJECT}:{TASK}")
        assert _stations(await _finish(world, Status.FAILED), "working") == []
        runs, _ = await _history(world)
        assert [(r.outcome, r.reason) for r in runs] == [("failed", REASON_INTERRUPTED)]

    asyncio.run(scenario())


# -- QA gate E2 --


def test_a_task_that_can_not_be_read_back_fails_alone(tmp_path, calls):
    """F1: the error used to leave the whole project idle, and again at every start."""

    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent")
        await world.tasks.insert_if_absent(PROJECT, make_task(id="other"), source="ui")
        original = world.saver.aget_tuple

        async def broken(cfg):
            if cfg["configurable"]["thread_id"].endswith(f":{TASK}"):
                raise RuntimeError("corrupt checkpoint")
            return await original(cfg)

        world.saver.aget_tuple = broken
        await _finish(world, Status.FAILED)
        for _ in range(3):
            if (await world.tasks.get(PROJECT, "other")).status is Status.DONE:
                break
            await _finish(world, Status.FAILED)
        assert (await world.tasks.get(PROJECT, "other")).status is Status.DONE

    asyncio.run(scenario())


def test_an_unreadable_deliverables_folder_does_not_fail_the_task(tmp_path, calls, monkeypatch):
    def denied(*args):
        raise PermissionError("no access")

    monkeypatch.setattr("core.pipeline.last_sequence", denied)

    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _finish(world)

    asyncio.run(scenario())


def test_a_task_that_keeps_bringing_the_process_down_is_given_up(tmp_path, calls):
    """F3: at most MAX_RESUMES times, so a crash loop can not spend without end."""

    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        for n in range(1, MAX_RESUMES + 2):
            calls.reached.clear()
            calls.release.clear()
            await _kill_during(world, calls, "SWE_agent", n=n)
        await _finish(world, Status.FAILED)
        assert calls.count == {"PM_agent": 1, "SWE_agent": MAX_RESUMES + 1}

    asyncio.run(scenario())


def test_nothing_is_resumed_while_the_budget_is_paused(tmp_path, calls, monkeypatch):
    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent")
        monkeypatch.setattr("core.pipeline.PipelineOrchestrator.is_budget_paused", lambda self: True)
        await _finish(world, Status.FAILED)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 1}

    asyncio.run(scenario())


def test_a_checkpoint_older_than_the_open_run_is_not_resumed(tmp_path, calls):
    """F6: another engine or checkpointer ran the task again in between."""

    async def scenario():
        world = World(tmp_path)
        _write_project(world.root, "none")
        await _kill_during(world, calls, "SWE_agent")
        await world.runs.supersede_open_runs(PROJECT, TASK, reason="x", finished_at=datetime.now())
        await world.runs.open_run(PROJECT, TASK, started_at=datetime.now(), seats=[])
        await _finish(world, Status.FAILED)
        assert calls.count == {"PM_agent": 1, "SWE_agent": 1}

    asyncio.run(scenario())


def test_the_mark_does_not_outlive_its_run():
    async def scenario():
        runs = InMemoryRunRepository()
        recorder = HistoryRecorder(runs, usage=TrackerUsage(UsageTracker()))
        task = {"id": TASK, "rework_count": 0}
        await recorder.handle(PROJECT, "task:created", {"task": task})
        recorder.mark_redone(PROJECT, TASK, "pm")
        await recorder.handle(PROJECT, "task:failed", {"task": task, "reason": "x"})
        await recorder.handle(PROJECT, "task:created", {"task": task})
        await recorder.handle(PROJECT, "station:update", {"task": task, "station": "pm", "status": "done"})
        newest = (await runs.list_runs(PROJECT, TASK))[0]
        assert [s.note for s in await runs.list_steps(newest.id)] == [None]

    asyncio.run(scenario())


RUNNER = Seat(id="runner", kind="run", builtin=False, display_name="執行", duty="", look="visor")
RUN_LINE = Lineup("main", (*DEFAULT_LINEUP.seats[:2], RUNNER, DEFAULT_LINEUP.seats[2]))


@pytest.mark.parametrize(("after", "found"), [
    ("intake", ("pm", True)),
    ("pm", ("swe", True)),
    ("swe", ("runner", True)),  # in the execution station: a new sandbox
    ("runner", ("qa", True)),
    ("qa", None),  # in ``done``: it writes the status and events itself
])
def test_which_stations_are_resumed(tmp_path, after, found):
    async def scenario():
        task = make_task()
        orch, _ = make_orchestrator(make_project(tmp_path, [task]))
        runner = PipelineGraphRunner(orch)
        graph, cfg = runner.compiled(RUN_LINE), runner._config(task, RUN_LINE)
        state = {**initial_state(task), "swe_output": "code", "rework_count": 2, "run_passed": True, "qa_passed": True}
        await graph.aupdate_state(cfg, state, as_node=after)
        assert await runner.restore_seat(task, RUN_LINE) == found
        if found:
            assert (task.swe_output, task.rework_count) == ("code", 2)

    asyncio.run(scenario())
