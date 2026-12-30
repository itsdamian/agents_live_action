"""A session line in Mock: from the task to the gate and on, without Docker, Claude or a network (AC1, AC2)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
from tests.pipeline_harness import make_project, make_task

from core.session.changes import ChangeStore, Conflict
from core.session.fake import FakeSession
from core.session.notes import NoteBook
from core.session.orchestrator import SessionOrchestrator, _Watch
from core.session.space import Account, Check, SpaceError, TurnEnd, Use
from core.stores import SessionRecord
from core.stores.memory import InMemoryNoteRepository, InMemoryRunRepository, InMemorySessionRepository
from core.task_history import HistoryRecorder, TrackerUsage
from core.usage_tracker import UsageTracker
from models.task import Status


class Line:
    def __init__(self, tmp_path, title, *, settings=None, pace=0.0, tracker=None, notes=None, **task):
        self.task = make_task(title=title, **task)
        self.project = make_project(tmp_path, [self.task])
        self.events, self.live, self.spaces, self.specs = [], [], [], []
        self.tracker = tracker or UsageTracker()
        self.sessions, self.runs = InMemorySessionRepository(), InMemoryRunRepository()
        self.changes = ChangeStore(tmp_path / "session-data")
        history = HistoryRecorder(self.runs, usage=TrackerUsage(self.tracker), line_seats=lambda p, line: [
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
            "demo", self.project, pipeline_id="main", settings=settings, sessions=self.sessions, space=space, changes=self.changes, notes=notes,
            default_model=lambda: "claude-sonnet-5-6", run_id=run_id, usage_tracker=self.tracker, on_event=on_event,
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
            self.agents = [a for a in await self.sessions.list_agents(self.session.id) if a.id != "lead"]

        asyncio.run(go())
        return self

    async def record(self):
        return await self.sessions.latest("demo", self.task.id)

    @property
    def names(self):
        return [e if e != "station:update" else f"{d['station']}:{d['status']}" for e, d in self.events if e != "usage:update"]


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
    async def check(n, files):
        return Check(None)

    line = Line(tmp_path, "[solo]")
    space_with(line, check=check)
    line.run(("approve",))
    assert "run:executed" not in line.names and line.at_gate.tests_passed is None


def test_a_test_that_can_not_run_fails_the_task_and_is_not_the_sessions_fault(tmp_path):
    async def check(n, files):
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


# -- money (AC11) -----------------------------------------------------------------------------------
class Paid(FakeSession):
    """Costs real money: ``price`` per event, by two models; the second one is a subagent's."""

    price = 0.1

    async def account(self):
        n = round(sum(self._costs.values()) / 0.02)  # events so far
        lead, helper = Use(n * 100, n * 10, round(n * self.price * 0.75, 6)), Use(n * 30, n * 3, round(n * self.price * 0.25, 6))
        self.asked = getattr(self, "asked", 0) + 1
        return Account(round(n * self.price, 6), 1 if self.asked % 2 else 0,
                       {"claude-sonnet-5-6": lead, "claude-haiku-5-5": helper} if n else {}, {"": lead, "fake-1": helper} if n else {})

    async def limit(self, budget_usd):
        self.limits = [*getattr(self, "limits", []), budget_usd]


def paid(line, price=0.1):
    def space(task, record):
        made = Paid(task, record, pace=0.05)
        made.price = price
        line.spaces.append(made)
        return made

    line.orch._space = space
    return line


def test_the_screens_the_history_and_the_account_name_the_same_cost(tmp_path):
    line = paid(Line(tmp_path, "[team]")).run(("reject", "x"), ("approve",))
    total = asyncio.run(line.spaces[0].account()).cost_usd
    run, _ = asyncio.run(_history(line))
    usage = [d for e, d in line.events if e == "usage:update"]
    assert total > 1 and line.session.cost_usd == total
    assert line.tracker.task_usage("demo", "task-001").cost == pytest.approx(total, abs=1e-6)
    assert run.cost_usd == pytest.approx(total, abs=1e-6)
    assert usage[-1]["project_usage"]["cost"] == pytest.approx(total, abs=1e-6)
    assert len(usage) > 2 and {r.model for r in line.tracker.records()} == {"claude-sonnet-5-6", "claude-haiku-5-5"}
    rows = {a.id: a for a in asyncio.run(line.sessions.list_agents(line.session.id))}
    assert rows["lead"].cost_usd + rows["fake-1"].cost_usd == pytest.approx(total, abs=1e-6)
    assert (rows["lead"].name, rows["lead"].status) == ("Lead", "done")


def test_mock_money_is_shown_but_charges_no_budget(tmp_path):
    line = Line(tmp_path, "[team]", tracker=UsageTracker(project_budget_usd=0.01)).run(("approve",))
    assert line.session.cost_usd > 0.01 and line.tracker.project_cost("demo") == 0
    assert line.tracker.task_usage("demo", "task-001").input_tokens > 0 and not line.orch.is_budget_paused()


def test_what_the_project_and_the_day_have_left_limits_the_session(tmp_path):
    tracker = UsageTracker(project_budget_usd=1.5, daily_budget_usd=100)
    asyncio.run(tracker.arecord("demo", "older", "anthropic", "claude-sonnet-5-6", 1, 1, cost=1.0))
    line = paid(Line(tmp_path, "[error]", tracker=tracker), price=0.4).run()
    assert line.spaces[0].limits[0] == 0.5
    assert line.session.error == "專案或每日預算已用完"
    assert line.orch.is_budget_paused() and [e for e in line.names if e == "devops:alert"] == ["devops:alert"]


def test_two_lines_share_what_is_left(tmp_path):
    tracker = UsageTracker(project_budget_usd=1.5)
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    a = paid(Line(tmp_path / "a", "[team]", tracker=tracker, id="t-a"), price=0.05)
    b = paid(Line(tmp_path / "b", "[team]", tracker=tracker, id="t-b"), price=0.05)

    async def go():
        work = asyncio.gather(a.orch.process_task(a.task), b.orch.process_task(b.task))
        for line in (a, b):
            await line.gate()
            line.orch.approve(line.task.id)
        await work

    asyncio.run(go())
    spent = tracker.project_cost("demo")
    assert spent == pytest.approx(a.spaces[0].price * 2 * len(a.spaces[0]._turns[1]), abs=1e-6)
    # Nothing is left: whoever looked last may go no further than what it has spent itself.
    assert spent > 1.5 and min(line.spaces[0].limits[-1] for line in (a, b)) == pytest.approx(spent / 2)


def test_nothing_is_counted_twice_after_a_restart(tmp_path):
    line = Line(tmp_path, "[team]")
    record = SessionRecord("s", "demo", "task-001", "main", "working", 2.0, settings=dict(line.orch.settings), created_at=datetime.now())

    async def go():
        await line.tracker.arecord("demo", "task-001", "anthropic", "claude-sonnet-5-6", 100, 10, cost=0.5)
        await line.sessions.create(record)
        space = Paid(line.task, record)
        space._costs[1] = 0.2  # 10 events, a dollar in all: 0.75 of it by Sonnet
        space.asked = 1
        await _Watch(line.orch, line.task, record, space, 1).usage()

    asyncio.run(go())
    assert line.tracker.task_usage("demo", "task-001").cost == pytest.approx(1.0)


# -- a restart of the backend, and stopping (AC10) ----------------------------------------------------
async def until(true):
    async with asyncio.timeout(5):
        while not true():
            await asyncio.sleep(0.005)


async def killed(line, when):
    """The backend dies as soon as ``when()``: nothing is cleaned up."""

    line.orch.enqueue(line.task)
    line.orch.start()
    await until(when)
    await line.orch.stop()


def reborn(tmp_path, old, *, space=None):
    """The same task in a new process. ``space``: what is still there at the runner."""

    (tmp_path / "again").mkdir()
    new = Line(tmp_path / "again", old.task.title, pace=0.01, tracker=old.tracker)
    new.sessions, new.runs, new.orch._sessions = old.sessions, old.runs, old.sessions
    new.changes = new.orch._changes = old.changes
    new.task.status, new.task.rework_count = old.task.status, old.task.rework_count
    if space is not None:
        new.orch._space = lambda task, record: space
    return new


async def finished(line, decide="approve"):
    line.orch.start()
    await line.gate()
    getattr(line.orch, decide)(line.task.id)
    await until(lambda: line.names[-1] in ("task:completed", "task:failed"))
    await line.orch.stop()
    return await line.record()


def test_a_session_that_went_on_alone_is_read_from_where_it_was(tmp_path):
    old = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        await killed(old, lambda: sum(d["status"] == "working" for e, d in old.live if e == "session:agent") >= 5)
        space, before = old.spaces[0], await old.record()
        new = reborn(tmp_path, old, space=space)
        assert await new.orch.restore_interrupted(new.task) == ("lead", False)
        return new, before, await finished(new)

    new, before, after = asyncio.run(go())
    assert before.status == "working" and before.output_offset > 0
    assert (after.id, after.status, after.turn, after.resumes) == (before.id, "done", 1, 0)
    assert new.names == ["lead:done", "run:executed", *APPROVED]  # not announced again
    ended = [d["agent_id"] for e, d in old.live + new.live if e == "session:agent" and d["status"] == "done"]
    assert sorted(ended) == ["fake-1", "fake-2", "fake-3"]
    said = next((new.project / "deliverables" / "task-001").glob("*lead.md")).read_text()
    assert "分成 3 部分" in said  # said before the restart


def test_a_turn_that_ended_while_nobody_looked(tmp_path):
    old = Line(tmp_path, "[solo]", pace=0.01)

    async def go():
        await killed(old, lambda: len(old.spaces) and old.spaces[0]._costs)
        space = old.spaces[0]
        whole = b"".join([c async for c in space.output(1, 0)])
        await old.sessions.update((await old.record()).id, output_offset=len(whole))  # all read, not acted on
        new = reborn(tmp_path, old, space=space)
        await new.orch.restore_interrupted(new.task)
        return await finished(new)

    after = asyncio.run(go())
    assert (after.status, after.turn, after.error) == ("done", 1, None)


@pytest.mark.parametrize("gone", [True, False])
def test_a_container_that_was_cut_off_is_resumed_in_a_new_turn(tmp_path, gone):
    old = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        await killed(old, lambda: any(e == "session:agent" for e, _ in old.live))
        space = old.spaces[0]
        await space.halt()  # as after a reboot: it ends with 143
        if gone:
            space._turns.clear()
        space._stopped = asyncio.Event()
        end_of, output = space.end_of, space.output

        async def cut(n):
            return TurnEnd(143) if n == 1 else await end_of(n)

        async def nothing(n, offset):
            if n > 1:
                async for c in output(n, offset):
                    yield c

        space.end_of, space.output = cut, nothing
        new = reborn(tmp_path, old, space=space)
        await new.orch.restore_interrupted(new.task)
        return await finished(new)

    after = asyncio.run(go())
    assert (after.status, after.turn, after.resumes) == ("done", 2, 1)


def test_resuming_has_a_limit(tmp_path):
    line = Line(tmp_path, "[team]")

    async def go():
        await line.sessions.create(SessionRecord("s", "demo", "task-001", "main", "working", 2.0, turn=4, output_offset=9, resumes=3,
                                                 settings={**line.orch.settings, "model": "claude-sonnet-5-6"}, created_at=datetime.now()))
        assert await line.orch.restore_interrupted(line.task)
        line.orch.start()
        await until(lambda: "task:failed" in line.names)
        await line.orch.stop()
        return await line.record()

    assert "不再自動接續" in asyncio.run(go()).error


def test_a_turn_that_never_began_starts_with_what_it_was_told(tmp_path):
    line = Line(tmp_path, "[solo]")

    async def go():
        await line.sessions.create(SessionRecord("s", "demo", "task-001", "main", "working", 2.0, turn=2, prompt="按鈕要綠色",
                                                 settings={**line.orch.settings, "model": "claude-sonnet-5-6"}, created_at=datetime.now()))
        line.changes.save_base("demo", "s", {})
        await line.orch.restore_interrupted(line.task)
        return await finished(line)

    after = asyncio.run(go())
    assert (after.status, after.turn, after.resumes, line.specs[0].prompt) == ("done", 2, 0, "按鈕要綠色")


@pytest.mark.parametrize("decide, last", [("approve", "task:completed"), ("reject", "task:awaiting_approval")])
def test_a_task_at_its_gate_waits_there_again(tmp_path, decide, last):
    old = Line(tmp_path, "[solo]")

    async def go():
        await killed(old, lambda: old.orch.is_awaiting_approval("task-001"))
        new = reborn(tmp_path, old, space=old.spaces[0])
        assert await new.orch.restore_gate(new.task) and new.orch.is_awaiting_approval("task-001")
        assert new.events == []
        new.orch.start()
        getattr(new.orch, decide)("task-001")
        await until(lambda: new.names and new.names[-1] == last)
        await new.orch.stop()
        return new, await new.record()

    new, record = asyncio.run(go())
    assert (record.turn, record.status) == ((1, "done") if decide == "approve" else (2, "awaiting_approval"))


def test_an_approval_is_not_asked_for_twice(tmp_path):
    """The backend dies between the approval and the end of the task."""

    old = Line(tmp_path, "[solo]")

    async def go():
        closing = asyncio.Event()

        async def close():
            closing.set()
            await asyncio.Event().wait()

        old.orch.enqueue(old.task)
        old.orch.start()
        await old.gate()
        old.spaces[0].close = close
        old.orch.approve("task-001")
        await closing.wait()
        assert (await old.record()).status == "writing" and not await old.orch.stop_task("task-001")
        await old.orch.stop()
        results = []
        for status in ("in_progress", "awaiting_approval"):  # the task's own row may be a step behind
            new = reborn(tmp_path / status, old)
            await new.sessions.update((await old.record()).id, status="writing")
            new.task.status = Status(status)
            taken = await (new.orch.restore_gate if status == "awaiting_approval" else new.orch.restore_interrupted)(new.task)
            assert taken and not new.orch.is_awaiting_approval("task-001")
            new.orch.start()
            await until(lambda: new.names and new.names[-1] == "task:completed")
            async with asyncio.timeout(5):
                while (await new.record()).status != "done":
                    await asyncio.sleep(0.005)
            await new.orch.stop()
            results.append(new.names)
        return results

    for status in ("in_progress", "awaiting_approval"):
        (tmp_path / status).mkdir()
    assert asyncio.run(go()) == [["task:completed"], ["task:approved", "task:completed"]]


def test_the_subagents_of_a_lost_container_are_not_at_work_any_more(tmp_path):
    old = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        await killed(old, lambda: any(e == "session:agent" for e, _ in old.live))
        new = reborn(tmp_path, old)  # nothing is left at the runner
        await new.orch.restore_interrupted(new.task)
        new.orch.start()
        await new.gate()
        now, rows = new.orch.now(), await new.sessions.list_agents((await new.record()).id)
        await new.orch.stop()
        return now, rows

    now, rows = asyncio.run(go())
    assert now["agents"] == [] and all(r.status != "working" and r.ended_at for r in rows)


def test_what_a_lost_container_cost_is_counted_also_when_it_was_the_last_try(tmp_path):
    old = paid(Line(tmp_path, "[team]"), price=0.01)

    async def go():
        await killed(old, lambda: any(r.output_offset for r in old.sessions._runs.values()))
        await old.sessions.update((await old.record()).id, resumes=3)
        space = old.spaces[0]
        space._costs[1] += 0.2  # ten more events while the backend was away

        async def has(n):
            return False

        space.has = has
        new = reborn(tmp_path, old, space=space)
        await new.orch.restore_interrupted(new.task)
        new.orch.start()
        await until(lambda: new.names and new.names[-1] == "task:failed")
        await new.orch.stop()
        return (await space.account()).cost_usd, await new.record()

    cost, record = asyncio.run(go())
    assert cost > 0 and record.cost_usd == pytest.approx(cost) == old.tracker.project_cost("demo")


def test_what_a_session_cost_is_counted_when_the_turn_could_not_be_followed(tmp_path):
    line, price = Line(tmp_path, "[solo]"), []

    def space(task, record):
        made = Paid(task, record)
        output = made.output

        async def breaks(n, offset):
            async for chunk in output(n, offset):
                yield chunk
            price.append((await made.account()).cost_usd)
            raise SpaceError("runner 無法使用")

        made.output = breaks
        return made

    line.orch._space = space
    line.run()
    assert price[0] > 0 and line.tracker.project_cost("demo") == pytest.approx(price[0])
    assert line.session.status == "failed" and line.session.cost_usd == pytest.approx(price[0])


def test_an_account_that_can_not_be_read_stays_for_the_sweep(tmp_path):
    line, closed = Line(tmp_path, "[solo]"), []

    def space(task, record):
        made = FakeSession(task, record, pace=0)

        async def away():
            raise SpaceError("gateway 無法使用")

        async def close():
            closed.append(1)

        made.account, made.close = away, close
        return made

    line.orch._space = space
    line.run()
    assert line.session.status == "failed" and not closed


def test_a_stop_just_before_the_question_is_refused(tmp_path):
    line = Line(tmp_path, "[solo]")
    set_status, asked = line.orch._set_task_status, []

    async def slow(task, status):
        if status is Status.AWAITING_APPROVAL:
            asked.append(await line.orch.stop_task(task.id))
        await set_status(task, status)

    line.orch._set_task_status = slow
    line.run(("approve",))
    assert asked == [False] and line.names[-1] == "task:completed"


def test_waiting_for_a_place_is_no_working_time(tmp_path):
    line = Line(tmp_path, "[fix]")
    line.orch.settings["timeout_min"] = 1.3 / 60
    space = line.orch._space

    def busy(task, record):
        made = space(task, record)
        start = made.start

        async def queued(n, spec):
            await asyncio.sleep(0.5 if n == 1 else 0)
            await start(n, spec)

        made.start = queued
        return made

    line.orch._space = busy
    line.run(("approve",))
    assert line.session.status == "done" and line.session.turn == 2


def test_nothing_is_taken_up_without_an_open_session(tmp_path):
    line = Line(tmp_path, "[solo]").run(("approve",))

    async def go():
        return await line.orch.restore_gate(line.task), await line.orch.restore_interrupted(line.task)

    assert asyncio.run(go()) == (False, None)


def test_stopping_a_task(tmp_path):
    line = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        assert not await line.orch.stop_task("other")
        await until(lambda: any(e == "session:agent" for e, _ in line.live))
        assert await line.orch.stop_task("task-001")
        cost = (await line.spaces[0].account()).cost_usd
        await work
        assert (await line.spaces[0].account()).cost_usd == cost
        return await line.record(), await line.sessions.list_agents((await line.record()).id)

    record, agents = asyncio.run(go())
    assert (record.status, record.error) == ("stopped", "使用者中止") and line.names[-1] == "task:failed"
    assert line.events[-1][1]["reason"] == "使用者中止" and "stopped" in {a.status for a in agents}


def test_a_task_that_waits_for_the_user_is_not_stopped_this_way(tmp_path):
    line = Line(tmp_path, "[solo]")

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await line.gate()
        assert not await line.orch.stop_task("task-001")
        line.orch.approve("task-001")
        await work

    asyncio.run(go())
    assert line.names[-1] == "task:completed"


# -- the changes (plan S9, S10) --------------------------------------------------------------------
DEMO = "mock-demo/task-001.md"


def test_nothing_is_in_the_project_before_the_approval(tmp_path):
    line = Line(tmp_path, "[solo]")

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await line.gate()
        there, record = (Path(line.project) / DEMO).exists(), await line.record()
        assert await line.orch.deliver("task-001")
        written = (Path(line.project) / DEMO).read_text()
        assert not await line.orch.deliver("task-001")
        await work
        return there, record, written, await line.record()

    there, record, written, after = asyncio.run(go())
    assert not there and "示範" in written
    assert record.changes["files"] == [{"path": DEMO, "kind": "added", "added": 3, "removed": 0, "binary": False}]
    assert (after.status, after.changes["state"]) == ("done", "applied") and line.names[-3:] == APPROVED


@pytest.mark.parametrize("how", ["deliver", "approve"])
def test_a_conflict_leaves_the_task_at_its_gate(tmp_path, how):
    line = Line(tmp_path, "[solo]")
    mine = Path(line.project) / DEMO

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await line.gate()
        mine.parent.mkdir()
        mine.write_text("mine")
        if how == "deliver":
            with pytest.raises(Conflict):
                await line.orch.deliver("task-001")
        else:
            line.orch.approve("task-001")
            await until(lambda: line.names.count("task:awaiting_approval") == 2)
        await line.gate()
        assert (await line.record()).status == "awaiting_approval" and mine.read_text() == "mine"
        mine.unlink()
        assert await line.orch.deliver("task-001")
        await work

    asyncio.run(go())
    assert mine.exists() and line.names[-1] == "task:completed"


def test_abandoned_nothing_is_written_and_it_can_still_be_looked_at(tmp_path):
    line = Line(tmp_path, "[solo]").run(("abandon",))
    assert (line.session.status, line.session.error, line.names[-1]) == ("failed", "使用者放棄", "task:failed")
    assert not (Path(line.project) / DEMO).exists() and "task:approved" not in line.names
    assert line.changes.proposal("demo", line.session.id)[0][0].path == DEMO


def test_a_wish_may_bring_more_money(tmp_path):
    line = Line(tmp_path, "[solo]").run(("reject", "再改", 5.0), ("approve",))
    assert line.session.budget_usd == 5.0 and line.spaces[0]._budget == 5.0 and line.session.turn == 2


def test_no_other_decision_while_the_changes_are_written(tmp_path):
    line = Line(tmp_path, "[solo]")

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await line.gate()
        line.orch._deciding.add("task-001")
        assert not line.orch.reject("task-001", "no", 9.0) and not line.orch.abandon("task-001")
        assert not await line.orch.deliver("task-001") and not line.orch._raised
        line.orch._deciding.clear()
        await line.orch.deliver("task-001")
        await work

    asyncio.run(go())
    assert line.names[-1] == "task:completed"


def test_what_a_stopped_task_has_done_is_kept_to_look_at(tmp_path):
    line = Line(tmp_path, "[team]", pace=0.05)

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await until(lambda: line.live)
        assert await line.orch.stop_task("task-001")
        await work
        return await line.record()

    record = asyncio.run(go())
    assert record.status == "stopped" and record.changes["files"][0]["path"] == DEMO
    assert not (Path(line.project) / DEMO).exists()


def test_when_the_test_can_not_run_the_changes_are_kept(tmp_path):
    line = Line(tmp_path, "[solo]")
    make = line.orch._space

    def space(task, record):
        made = make(task, record)

        async def check(n, files):
            raise SpaceError("runner 無法使用")

        made.check = check
        return made

    line.orch._space = space
    line.run()
    assert (line.session.status, line.session.error) == ("failed", "runner 無法使用")
    assert line.session.changes["files"][0]["path"] == DEMO


def test_a_second_try_to_open_hands_over_the_same_copy(tmp_path):
    line = Line(tmp_path, "[solo]")
    (Path(line.project) / "a.txt").write_text("first")
    given = []

    class Space:
        exclude = []

        async def open(self, files):
            given.append(files)

    async def go():
        record = SessionRecord("ab" * 16, "demo", "task-001", "main", "working", 2.0)
        await line.orch._open(record, Space())
        (Path(line.project) / "a.txt").write_text("second")
        await line.orch._open(record, Space())

    asyncio.run(go())
    assert given[0] == given[1] and given[0]["a.txt"] == b"first"


def test_a_failed_or_abandoned_task_leaves_its_proposals(tmp_path):
    for title, decisions in (("[team]", [("abandon",)]), ("[team]", [("reject", "再改"), ("abandon",)])):
        repo = InMemoryNoteRepository()
        folder = tmp_path / str(len(decisions))
        folder.mkdir()
        Line(folder, title, notes=NoteBook(repo)).run(*decisions)
        (note,) = repo._notes.values()  # the last turn's in place of the first one's
        assert note.status == "proposed" and note.task_id == "task-001"


def test_proposals_that_can_not_be_read_do_not_fail_the_task(tmp_path):
    line = Line(tmp_path, "[team]", notes=NoteBook(InMemoryNoteRepository()))
    make = line.orch._space

    def space(task, record):
        made = make(task, record)

        async def notes():
            raise SpaceError("gone")

        made.notes = notes
        return made

    line.orch._space = space
    assert line.run(("approve",)).session.status == "done"


def test_the_session_is_told_the_notes_of_its_start(tmp_path):
    repo = InMemoryNoteRepository()
    book = NoteBook(repo)
    asyncio.run(book.add("demo", "API 一律回傳 JSON"))
    asyncio.run(book.add("other", "別的專案"))
    line = Line(tmp_path, "[solo]", notes=book)
    line.run(("reject", "再改"), ("approve",))
    assert all("[1] API 一律回傳 JSON" in s.system and "別的專案" not in s.system for s in line.specs) and len(line.specs) == 2


# -- what everyone ran ----------------------------------------------------------------------------------
TEST_COMMAND = "（示範）執行專案測試"


def ran(line, session):
    return line.changes.commands("demo", session.id)


def test_what_everyone_ran_is_kept_by_turn(tmp_path):
    line = Line(tmp_path, "[fix]").run(("approve",))
    assert ran(line, line.session) == {"lead": [{"turn": n, "command": TEST_COMMAND} for n in (1, 2)]}
    (tmp_path / "team").mkdir()
    team = Line(tmp_path / "team", "[team]").run(("approve",))
    assert ran(team, team.session) == {
        "lead": [{"turn": 1, "command": TEST_COMMAND}], "fake-3": [{"turn": 1, "command": "pytest -q tests"}]}


def test_commands_are_not_kept_twice_after_a_restart(tmp_path):
    old = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        await killed(old, lambda: old.spaces and old.spaces[0]._costs.get(1, 0) > 0.17)  # the 9th event; pytest was the 8th
        assert list(ran(old, await old.record())) == ["fake-3"]
        new = reborn(tmp_path, old, space=old.spaces[0])
        await new.orch.restore_interrupted(new.task)
        return new, await finished(new)

    new, after = asyncio.run(go())
    assert {a: len(c) for a, c in ran(new, after).items()} == {"lead": 1, "fake-3": 1}


def test_the_lead_is_named_from_the_start(tmp_path):
    line = Line(tmp_path, "[solo]", pace=0.05)

    async def go():
        work = asyncio.create_task(line.orch.process_task(line.task))
        await until(lambda: line.sessions._agents)
        (lead,) = await line.sessions.list_agents((await line.record()).id)
        await line.gate()
        (after,) = await line.sessions.list_agents((await line.record()).id)
        line.orch.approve(line.task.id)
        await work
        return lead, after

    lead, after = asyncio.run(go())
    assert (lead.id, lead.status, lead.ended_at) == ("lead", "working", None)
    assert after.status == "done" and after.summary and after.ended_at and after.started_at == lead.started_at


def test_commands_that_can_not_be_kept_do_not_fail_the_task(tmp_path, monkeypatch):
    def full(*_):
        raise OSError("no space left")

    monkeypatch.setattr(ChangeStore, "save_commands", full)
    assert Line(tmp_path, "[solo]").run(("approve",)).session.status == "done"


def test_nobody_is_at_work_when_the_runner_is_gone(tmp_path):
    line = Line(tmp_path, "[team]", pace=0.03)
    made = line.orch._space

    def space(task, record):
        found = made(task, record)
        output = found.output

        async def breaks(n, offset):
            i = 0
            async for chunk in output(n, offset):
                yield chunk
                i += 1
                if i == 4:
                    raise SpaceError("runner 沒有回應")

        async def gone():
            raise SpaceError("runner 沒有回應")

        found.output, found.halt = breaks, gone
        return found

    line.orch._space = space
    line.run()
    rows = asyncio.run(line.sessions.list_agents(line.session.id))
    assert line.session.status == "failed" and len(rows) > 1
    assert all(r.status != "working" and r.ended_at for r in rows)


def test_nobody_is_at_work_when_sessions_can_not_run_after_a_restart(tmp_path):
    old = Line(tmp_path, "[team]", pace=0.03)

    async def go():
        await killed(old, lambda: any(e == "session:agent" for e, _ in old.live))
        new = reborn(tmp_path, old)

        def none(task, record):
            raise SpaceError("需要 runner 和 gateway")

        new.orch._space = none
        await new.orch.restore_interrupted(new.task)
        new.orch.start()
        await until(lambda: "task:failed" in new.names)
        await new.orch.stop()
        return await new.sessions.list_agents((await new.record()).id)

    rows = asyncio.run(go())
    assert len(rows) > 1 and all(r.status != "working" and r.ended_at for r in rows)
