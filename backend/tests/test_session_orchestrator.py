"""A session line in Mock: from the task to the gate and on, without Docker, Claude or a network (AC1, AC2)."""

from __future__ import annotations

import asyncio

import pytest
from tests.pipeline_harness import make_project, make_task

from core.session.fake import FakeSession
from core.session.orchestrator import SessionOrchestrator
from core.session.space import Check, SpaceError
from core.stores.memory import InMemoryRunRepository, InMemorySessionRepository
from core.task_history import HistoryRecorder, TrackerUsage
from core.usage_tracker import UsageTracker


class Line:
    def __init__(self, tmp_path, title, *, settings=None, pace=0.0, **task):
        self.task = make_task(title=title, **task)
        self.project = make_project(tmp_path, [self.task])
        self.events, self.live, self.spaces, self.specs = [], [], [], []
        self.sessions, self.runs = InMemorySessionRepository(), InMemoryRunRepository()
        history = HistoryRecorder(self.runs, usage=TrackerUsage(UsageTracker()), line_seats=lambda p, line: [
            s.snapshot() for s in self.orch.line(line).seats])

        async def on_event(event, data):
            await history.handle("demo", event, data, "main")
            self.events.append((event, data))

        def space(task, record):
            made = FakeSession(task, record, pace=pace)
            start = made.start

            async def noted(n, spec):
                self.specs.append(spec)
                await start(n, spec)

            made.start = noted
            self.spaces.append(made)
            return made

        async def run_id(task_id):
            run = await self.runs.find_open_run("demo", task_id)
            return run and run.id

        self.orch = SessionOrchestrator(
            "demo", self.project, pipeline_id="main", settings=settings, sessions=self.sessions, space=space,
            default_model="claude-sonnet-5-6", run_id=run_id, on_event=on_event,
            on_live_event=lambda e, d: self.live.append((e, d)))

    async def gate(self):
        async with asyncio.timeout(5):
            while not self.orch.is_awaiting_approval(self.task.id):
                await asyncio.sleep(0.005)

    def run(self, *decisions):
        async def go():
            work = asyncio.create_task(self.orch.process_task(self.task))
            for decide, *args in decisions:
                await self.gate()
                self.at_gate = await self.record()
                getattr(self.orch, decide)(self.task.id, *args)
            async with asyncio.timeout(5):
                await work
            self.session = await self.record()
            self.agents = await self.sessions.list_agents(self.session.id)

        asyncio.run(go())
        return self

    async def record(self):
        return await self.sessions.latest("demo", self.task.id)

    @property
    def names(self):
        return [e if e != "station:update" else f"{d['station']}:{d['status']}" for e, d in self.events]


START = ["task:created", "lead:working", "lead:done", "run:executed"]
APPROVED = ["task:awaiting_approval", "task:approved", "task:completed"]


def test_a_team_works_waits_for_the_user_and_is_done(tmp_path):
    line = Line(tmp_path, "加上登入 [team]").run(("approve",))
    assert line.names == [*START, *APPROVED]
    gate = dict(line.events)["task:awaiting_approval"]
    assert (gate["station"], gate["approval"]) == ("lead", "after_qa")  # though the task asks for no approval
    assert line.at_gate.status == "awaiting_approval" and line.at_gate.tests_passed is True
    s = line.session
    assert (s.status, s.turn, s.error, s.run_id is not None) == ("done", 1, None, True)
    assert s.cost_usd > 0 and s.output_offset > 0 and s.settings["model"] == "claude-sonnet-5-6"
    assert [(a.name, a.status, bool(a.summary)) for a in line.agents] == [
        ("寫後端", "done", True), ("寫前端", "done", True), ("寫測試", "done", True)]
    # How the lead divides the work is kept with the task (R2).
    said, tests = sorted((line.project / "deliverables" / line.task.id).iterdir())
    assert "分成 3 部分" in said.read_text() and "全部通過" in tests.read_text()


def test_what_the_subagents_do_goes_to_the_live_channel_only(tmp_path):
    line = Line(tmp_path, "[team]", pace=0.02).run(("approve",))
    seen = [d for e, d in line.live if e == "session:agent"]
    for id in ("fake-1", "fake-2", "fake-3"):
        mine = [d for d in seen if d["agent_id"] == id]
        assert mine[0]["status"] == "working" and mine[-1]["status"] == "done"
        assert any(d["action"].startswith("Write ") for d in mine)
    usage = [d["cost_usd"] for e, d in line.live if e == "session:usage"]
    assert usage and usage == sorted(usage) and usage[-1] == line.session.cost_usd
    assert any(e == "agent:phase" and d["station"] == "lead" for e, d in line.live)
    assert not [e for e, _ in line.events if e.startswith(("session:", "agent:"))]


def test_many_actions_are_sent_at_a_measured_pace(tmp_path):
    line = Line(tmp_path, "[team]").run(("approve",))
    assert len(line.live) < 20


def test_alone(tmp_path):
    line = Line(tmp_path, "改個字 [solo]").run(("approve",))
    assert line.names == [*START, *APPROVED] and line.agents == []


def test_no_subagents_allowed_means_alone(tmp_path):
    assert Line(tmp_path, "x", settings={"max_total": 0}).run(("approve",)).agents == []


def test_failing_tests_go_back_to_the_same_session(tmp_path):
    line = Line(tmp_path, "[fix]").run(("approve",))
    assert line.names == [*START, "lead:rework", "lead:working", "lead:done", "run:executed", *APPROVED]
    assert (len(line.spaces), line.session.turn, line.task.rework_count) == (1, 2, 1)
    assert "預期 200，實際 500" in line.specs[1].prompt


def space_with(line, **changed):
    make = line.orch._space

    def space(task, record):
        made = make(task, record)
        for name, value in changed.items():
            setattr(made, name, value)
        return made

    line.orch._space = space


def test_a_project_without_tests_reaches_the_gate_marked_as_untested(tmp_path):
    async def check(n):
        return Check(None)

    line = Line(tmp_path, "[solo]")
    space_with(line, check=check)
    line.run(("approve",))
    assert "run:executed" not in line.names and line.at_gate.tests_passed is None


def test_a_test_that_can_not_run_fails_the_task_and_is_not_the_sessions_fault(tmp_path):
    async def check(n):
        raise SpaceError("系統測試無法執行：連不上 runner")

    line = Line(tmp_path, "[solo]")
    space_with(line, check=check)
    line.run()
    assert (line.names[-1], line.session.turn, line.task.rework_count) == ("task:failed", 1, 0)
    assert line.events[-1][1]["reason"] == line.session.error == "系統測試無法執行：連不上 runner"


def test_the_time_limit_holds_for_all_corrections_together(tmp_path):
    line = Line(tmp_path, "[fix]")
    line.orch.settings["timeout_min"] = 0.02  # 1.2 s
    space_with(line, _pace=0.1)
    line.run()
    assert line.names[-1] == "task:failed" and "時間達到上限" in line.session.error


def test_failing_tests_end_the_task_at_the_limit_and_never_reach_the_gate(tmp_path):
    line = Line(tmp_path, "[fix]", max_reworks=0).run()
    assert line.names == [*START, "task:failed"]
    assert line.session.status == "failed" and line.session.tests_passed is False
    assert "系統測試" in line.events[-1][1]["reason"]


def test_the_user_sends_it_back_as_often_as_they_like(tmp_path):
    line = Line(tmp_path, "[solo]", max_reworks=0).run(("reject", "按鈕要綠色"), ("reject", "再大一點"), ("approve",))
    assert line.names.count("task:rejected") == 2 and line.names[-1] == "task:completed"
    assert (len(line.spaces), line.session.turn, line.task.rework_count) == (1, 3, 0)
    assert "按鈕要綠色" in line.specs[1].prompt and "再大一點" in line.specs[2].prompt


@pytest.mark.parametrize("title, reason", [("[cap]", "費用達到上限（$2）"), ("[error]", "沒有正常結束：（示範）Claude Code 意外結束")])
def test_a_session_that_ends_badly_fails_the_task(tmp_path, title, reason):
    line = Line(tmp_path, title).run()
    assert line.names == ["task:created", "lead:working", "lead:error", "task:failed"]
    assert reason in line.events[-1][1]["reason"] and line.session.status == "failed"
    assert line.session.error == line.events[-1][1]["reason"] and line.spaces[0]._stopped.is_set()


def test_an_unexpected_error_cleans_up(tmp_path):
    line = Line(tmp_path, "[solo]")

    async def broken(*a):
        raise RuntimeError("boom")

    space_with(line, check=broken)

    async def go():
        with pytest.raises(RuntimeError):
            await line.orch.process_task(line.task)
        return await line.record()

    record = asyncio.run(go())
    assert record.status == "failed" and line.spaces[0]._stopped.is_set()


def test_a_backend_that_stops_leaves_the_session_for_the_next_one(tmp_path):
    line = Line(tmp_path, "[team]", pace=0.05)

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await asyncio.sleep(0.2)
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        return await line.record()

    record = asyncio.run(go())
    assert record.status == "working" and not line.spaces[0]._stopped.is_set()


def test_the_projects_rules_are_told_but_never_through_a_link(tmp_path):
    line = Line(tmp_path, "[solo]")
    (line.project / "CLAUDE.md").write_text("一律用 tab")
    line.run(("approve",))
    assert "一律用 tab" in line.specs[0].system
    (tmp_path / "b").mkdir()
    other = Line(tmp_path / "b", "[solo]")
    (tmp_path / "secret").write_text("外面的秘密")
    (other.project / "CLAUDE.md").symlink_to(tmp_path / "secret")
    other.run(("approve",))
    assert "外面的秘密" not in other.specs[0].system


def test_the_history_names_the_lead_and_every_step(tmp_path):
    line = Line(tmp_path, "[fix]").run(("reject", "x"), ("approve",))
    run, steps = asyncio.run(_history(line))
    assert [s["id"] for s in run.seats] == ["lead"] and run.outcome == "done" and run.pipeline_id == "main"
    assert [(s.kind, s.status) for s in steps] == [
        ("station", "done"), ("rework", "rework"), ("station", "done"), ("gate", "rejected"), ("rework", "rework"),
        ("station", "done"), ("gate", "approved")]


async def _history(line):
    [run] = await line.runs.list_runs("demo", line.task.id)
    return run, await line.runs.list_steps(run.id)


def test_two_lines_at_once_do_not_mix(tmp_path):
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    a, b = Line(tmp_path / "a", "[team]", pace=0.01, id="t-a"), Line(tmp_path / "b", "[cap]", pace=0.01, id="t-b")

    async def go():
        work = asyncio.gather(a.orch.process_task(a.task), b.orch.process_task(b.task))
        await a.gate()
        a.orch.approve("t-a")
        await work

    asyncio.run(go())
    assert a.names[-1] == "task:completed" and b.names[-1] == "task:failed"
    assert {d["task_id"] for _, d in a.live} == {"t-a"} and {d["task_id"] for _, d in b.live} == {"t-b"}
