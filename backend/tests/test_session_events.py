"""Claude Code's output becomes events (plan S7, S12): from recorded runs, in any pieces."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.session.events import ACTION_MAX, MAX_LINE, OutputReader, parse
from core.session.secrets import HIDDEN, has_secret, hide

FIXTURES = Path(__file__).parent / "fixtures" / "session"


def line(**event) -> bytes:
    return json.dumps(event).encode() + b"\n"


def tool(name, agent=None, **given) -> bytes:
    return line(type="assistant", agent_id=agent, message={"content": [{"type": "tool_use", "name": name, "input": given}]})


def test_a_recorded_team():
    events = OutputReader().feed((FIXTURES / "team.jsonl").read_bytes())
    started = {e.agent: e.name for e in events if e.kind == "started"}
    assert sorted(started.values()) == ["Write a", "Write b"]
    for agent, name in started.items():
        mine = [e for e in events if e.agent == agent]
        assert [e.kind for e in mine] == ["started", "action", "text", "ended"]
        assert mine[1].text == f"Bash echo {name[-1]} > /work/{name[-1]}.txt" and mine[-1].ok and mine[-1].text == f"{name[-1]} written"
    assert [e.text for e in events if e.kind == "result"] == ["Waiting for both.", "done", "done"]
    assert events[0].agent is None and events[0].text == "Two parts, two subagents."


def test_a_refused_subagent_never_appears():
    events = OutputReader().feed((FIXTURES / "limits.jsonl").read_bytes())
    assert [e.name for e in events if e.kind == "started"] == ["Write b", "Write c"]
    assert sum(e.kind == "action" and e.agent is None for e in events) == 4  # the lead did try


@pytest.mark.parametrize("size", [1, 7, 4096])
def test_the_pieces_do_not_matter_and_a_new_reader_goes_on_at_the_offset(size):
    data = (FIXTURES / "team.jsonl").read_bytes()
    whole = OutputReader().feed(data)
    reader, events = OutputReader(), []
    for i in range(0, len(data) // 2, size):
        events += reader.feed(data[i : i + size])
    again = OutputReader(reader.offset)
    again.resume({e.agent for e in events if e.kind == "started"})
    events += again.feed(data[reader.offset :])
    assert events == whole and again.offset == len(data)


def test_a_line_without_its_end_waits():
    reader, data = OutputReader(), tool("Read", file_path="/work/src/a.py")
    assert reader.feed(data[:-1]) == [] and reader.offset == 0
    assert [e.text for e in reader.feed(b"\n")] == ["Read a.py"] and reader.offset == len(data)


def test_what_is_unknown_or_broken_is_skipped():
    for bad in (b"", b"not json", b"[]", b"3", b"{}", line(type="new"), line(type="assistant"), line(type="assistant", message={"content": "x"}),
                line(type="assistant", message={"content": [1, {"type": "tool_use"}]}), line(type="system", subtype="task_started"),
                line(type="system", subtype="task_started", task_id=5), line(type="system", subtype="task_started", task_id="b", task_type="local_bash")):
        assert parse(bad) == []
    assert parse(line(type="result", result=None))[0].ok is False  # not known to be fine is not fine


def test_the_end_of_a_background_command_is_not_the_end_of_a_subagent():
    reader = OutputReader()
    done = line(type="system", subtype="task_notification", task_id="b1", status="completed")
    assert reader.feed(done) == []
    reader.feed(line(type="system", subtype="task_started", task_id="b1", task_type="local_agent", description="x"))
    assert [e.kind for e in reader.feed(done)] == ["ended"]


def test_a_line_that_is_far_too_long_is_dropped_and_reading_goes_on():
    reader = OutputReader()
    junk = b"x" * (MAX_LINE + 10)
    assert reader.feed(junk) == [] and reader.feed(b"rest") == []
    events = reader.feed(b"\n" + tool("Read", file_path="a"))
    assert [e.text for e in events] == ["Read a"]
    assert reader.offset == len(junk) + 5 + len(tool("Read", file_path="a"))


def test_an_action_is_one_short_line_without_secrets():
    reader = OutputReader()
    (event,) = reader.feed(tool("Bash", command="export API_KEY=abcdef123456\n\x1b[31mecho  " + "x" * 500))
    assert len(event.text) == ACTION_MAX and "\n" not in event.text and "\x1b" not in event.text
    assert "abcdef" not in event.text and HIDDEN in event.text


@pytest.mark.parametrize("text", [
    "sk-ant-api03-abcdefghijklmnop", "ghp_" + "a" * 36, "AKIA" + "A" * 16, "password: hunter22", 'DB_PASSWORD="hunter22"',
    "Authorization: Bearer abcdefghijk", "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----", '"client_secret": "abcdef123"',
])
def test_secrets_are_seen(text):
    assert has_secret(text) and HIDDEN in hide(text)


@pytest.mark.parametrize("text", [
    "金額一律用整數分", "token 用完要重新登入", "API_KEY=$API_KEY", "read the secret from the environment", "max_tokens: 4096", "password 欄位最多 72 字",
    "task-key-value store", "sk-1",
])
def test_ordinary_text_stays(text):
    assert hide(text) == text
