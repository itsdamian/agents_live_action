"""Several lines in one project and how a task picks one (live-action-hud plan 10.1, 10.2a E-d; Task 41).

Pure functions only: ``validate_route``, ``validate_pipelines``, ``route_matches``,
``select_pipeline`` in ``models.lineup``, the ``pipeline_id`` of the event envelope, and the
``Task`` dump that stays as it was for a task naming no line.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from core.stores import PipelineRecord
from core.ws_manager import make_event
from models.lineup import (
    MAX_PIPELINES,
    route_matches,
    select_pipeline,
    validate_pipelines,
    validate_route,
)
from models.task import Priority, Status, Task

ROSTER = {"pm": "make", "swe": "make", "qa": "check", "go-run": "run", "java-run": "run", "designer": "make"}


def line(pid: str, seats=("pm", "swe", "qa"), *, default=False, route=None) -> PipelineRecord:
    return PipelineRecord(pid, pid, default, tuple(seats), route=route)


MAIN = line("main", default=True)
GO = line("go-line", ("pm", "swe", "go-run", "qa"), route={"title_regex": r"\bgo\b"})
URGENT = line("urgent", route={"priority_in": ["critical", "high"]})
BOTH = line("both", route={"title_regex": "java", "priority_in": ["low"]})


# -- choosing a line --------------------------------------------------------------------------------

@pytest.mark.parametrize(("pipelines", "requested", "title", "priority", "expected", "warned"), [
    # A task that names a line that exists goes there, whatever the rules say.
    ([MAIN, GO], "go-line", "anything", "medium", "go-line", False),
    ([MAIN, GO], "main", "write go code", "medium", "main", False),
    # A line that no longer exists: the default, with a warning.
    ([MAIN, GO], "gone", "write go code", "medium", "main", True),
    # No request: the first matching rule, top to bottom.
    ([MAIN, GO, URGENT], None, "write Go code", "high", "go-line", False),
    ([MAIN, URGENT, GO], None, "write Go code", "high", "urgent", False),
    ([MAIN, GO, URGENT], None, "write java code", "critical", "urgent", False),
    # Nothing matches: the default.
    ([MAIN, GO, URGENT], None, "write java code", "medium", "main", False),
    ([MAIN, GO], None, "gopher facts", "medium", "main", False),  # \bgo\b, not a prefix
    # Every key of a rule has to match.
    ([MAIN, BOTH], None, "java thing", "low", "both", False),
    ([MAIN, BOTH], None, "java thing", "high", "main", False),
    ([MAIN, BOTH], None, "kotlin thing", "low", "main", False),
    # An empty request counts as none.
    ([MAIN, GO], "", "go", "medium", "go-line", False),
    # A single line: always it.
    ([MAIN], None, "go", "critical", "main", False),
    # The default line's position does not matter.
    ([GO, MAIN], None, "nothing", "medium", "main", False),
])
def test_select_pipeline(pipelines, requested, title, priority, expected, warned):
    chosen, warning = select_pipeline(pipelines, requested=requested, title=title, priority=priority)
    assert chosen == expected
    assert (warning is not None) is warned
    if warned:
        assert requested in warning and expected in warning


def test_a_rule_on_the_default_line_is_never_used_to_pick_it_over_another():
    odd_default = line("main", default=True, route={"title_regex": "go"})
    assert select_pipeline([odd_default, GO], requested=None, title="go", priority="low") == ("go-line", None)


def test_select_pipeline_takes_a_priority_enum():
    assert select_pipeline([MAIN, URGENT], requested=None, title="x", priority=Priority.HIGH) == ("urgent", None)


def test_no_lines_at_all_means_main():
    assert select_pipeline([], requested=None, title="x", priority="low") == ("main", None)


@pytest.mark.parametrize(("route", "title", "priority", "expected"), [
    (None, "x", "low", False),
    ({}, "x", "low", False),
    ({"title_regex": "LOGIN"}, "fix the login page", "low", True),  # case insensitive
    ({"title_regex": "^fix"}, "please fix", "low", False),
    ({"priority_in": ["low", "medium"]}, "x", "medium", True),
    ({"priority_in": ["low"]}, "x", "critical", False),
    ({"title_regex": "("}, "(", "low", False),  # a broken pattern (not stored, but never raises)
])
def test_route_matches(route, title, priority, expected):
    assert route_matches(route, title, priority) is expected


# -- the rule of one line -----------------------------------------------------------------------------

@pytest.mark.parametrize("route", [
    None,
    {"title_regex": "go|golang"},
    {"priority_in": ["critical"]},
    {"title_regex": "api", "priority_in": ["high", "low"]},
])
def test_good_routes(route):
    assert validate_route(route) == []


@pytest.mark.parametrize(("route", "fragment"), [
    ("go", "物件"),
    ({}, "至少"),
    ({"title": "go"}, "多了"),
    ({"title_regex": ""}, "title_regex"),
    ({"title_regex": 3}, "title_regex"),
    ({"title_regex": "x" * 201}, "title_regex"),
    ({"title_regex": "(unclosed"}, "正規表示式"),
    ({"priority_in": []}, "priority_in"),
    ({"priority_in": "high"}, "priority_in"),
    ({"priority_in": ["urgent"]}, "priority_in"),
    ({"priority_in": ["low", "low"]}, "priority_in"),
])
def test_bad_routes(route, fragment):
    errors = validate_route(route)
    assert errors and any(fragment in e["message"] or fragment in e["field"] for e in errors), errors


def test_the_default_line_takes_no_rule():
    assert validate_route(None, is_default=True) == []
    errors = validate_route({"title_regex": "x"}, is_default=True, field="pipelines[main].route")
    assert errors == [{"field": "pipelines[main].route", "message": errors[0]["message"]}]
    assert "預設線" in errors[0]["message"]


# -- the lines of a project as a whole (E-d) ----------------------------------------------------------

def test_good_sets_of_lines():
    assert validate_pipelines([MAIN], ROSTER) == []
    assert validate_pipelines([MAIN, GO, URGENT], ROSTER) == []
    # One run agent on two lines, each with its own make seat in front.
    assert validate_pipelines([line("main", ("swe", "go-run"), default=True), line("other", ("designer", "go-run", "qa"))], ROSTER) == []


def messages(errors) -> str:
    return " | ".join(f"{e['field']}: {e['message']}" for e in errors)


@pytest.mark.parametrize(("pipelines", "fragment"), [
    ([], "1–3"),
    ([MAIN, GO, URGENT, line("fourth")], f"1–{MAX_PIPELINES}"),
    ([MAIN, line("main")], "重複"),
    ([line("a"), line("b")], "預設線"),
    ([MAIN, line("b", default=True)], "預設線"),
    ([MAIN, line("other", ("pm", "ghost"))], "pipelines[other].seats: 沒有這個 agent：ghost"),
    ([MAIN, line("other", ("qa", "pm"))], "pipelines[other].seats: 第一席"),
    ([MAIN, line("other", ("go-run", "swe"))], "pipelines[other].seats: 「go-run」是執行站"),
    ([MAIN, line("other", route={"priority_in": ["nope"]})], "pipelines[other].route.priority_in"),
    ([line("main", default=True, route={"title_regex": "x"}), GO], "pipelines[main].route"),
])
def test_bad_sets_of_lines(pipelines, fragment):
    assert fragment in messages(validate_pipelines(pipelines, ROSTER))


def test_a_make_seat_on_another_line_does_not_count():
    # Each line is checked on its own: SWE on main does not make a run seat on "solo" valid.
    errors = validate_pipelines([line("main", ("swe", "go-run"), default=True), line("solo", ("go-run",))], ROSTER)
    assert [e["field"] for e in errors] == ["pipelines[solo].seats", "pipelines[solo].seats"]


# -- the envelope and the task --------------------------------------------------------------------------

def test_the_envelope_names_the_line_only_when_given():
    assert make_event("station:update", "p", {"a": 1}) == {"event": "station:update", "project_id": "p", "data": {"a": 1}}
    assert make_event("station:update", "p", {"a": 1}, None) == {"event": "station:update", "project_id": "p", "data": {"a": 1}}
    assert make_event("station:update", "p", {"a": 1}, "go-line") == {
        "event": "station:update", "project_id": "p", "data": {"a": 1}, "pipeline_id": "go-line"}
    assert make_event("x", "p", {}, pipeline_id="main")["pipeline_id"] == "main"


def test_broadcast_passes_the_line_on():
    import asyncio

    from core.ws_manager import WSManager

    class Socket:
        def __init__(self):
            self.sent = []

        async def send_json(self, message):
            self.sent.append(message)

    manager = WSManager()
    socket = Socket()
    manager._connections["p"].add(socket)

    async def scenario():
        await manager.broadcast("p", "agent:phase", {"x": 1}, "go-line")
        await manager.broadcast("p", "agent:phase", {"x": 2})

    asyncio.run(scenario())
    assert socket.sent == [
        {"event": "agent:phase", "project_id": "p", "data": {"x": 1}, "pipeline_id": "go-line"},
        {"event": "agent:phase", "project_id": "p", "data": {"x": 2}},
    ]


def _task(**over) -> Task:
    now = datetime(2026, 12, 4, 9, 0)
    return Task(id="task-001", title="t", description="d", priority=Priority.MEDIUM, status=Status.PENDING,
                created_at=now, updated_at=now, **over)


def test_a_task_without_a_line_dumps_as_before():
    dumped = _task().model_dump(mode="json")
    assert "pipeline_id" not in dumped
    assert set(dumped) == {"id", "title", "description", "priority", "status", "approval", "rework_count",
                           "max_reworks", "created_at", "updated_at", "pm_output", "swe_output", "qa_output"}


def test_a_task_with_a_line_carries_it():
    task = _task(pipeline_id="go-line")
    assert task.model_dump()["pipeline_id"] == "go-line"
    assert Task.model_validate(task.model_dump()).pipeline_id == "go-line"
    assert Task.model_validate(_task().model_dump()).pipeline_id is None
