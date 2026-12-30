"""What the lead is told: every part, in order, within its limits (plan S2, S14)."""

from __future__ import annotations

from core.session.prompts import CLAUDE_MD_MAX, DELEGATION, LEAD, NOTES_HOWTO, roles, system_prompt, task_prompt
from core.stores import AgentRecord
from models.session_line import DEFAULTS
from models.task import Task


def agent(id, kind="make", builtin=False, prompt="Do it.", llm=None):
    return AgentRecord(id, builtin, kind, id.upper(), "duty", "cap", prompt, llm=llm)


def test_the_smallest_prompt():
    assert system_prompt(DEFAULTS) == "\n\n".join(
        [LEAD, DELEGATION["auto"], "At most 4 subagents at once and 10 for the whole task.", NOTES_HOWTO])


def test_every_part_is_there_in_order():
    text = system_prompt({**DEFAULTS, "delegation": "encourage", "instructions": "Use tabs."}, claude_md="Rule one.",
                         notes=[{"id": 7, "text": "金額一律用\n整數分"}], commands=[["go", "test", "./..."]])
    places = [text.index(p) for p in (LEAD, DELEGATION["encourage"], "At most 4", "- `go test ./...`", "Use tabs.", "Rule one.",
                                      "[7] 金額一律用 整數分", NOTES_HOWTO)]
    assert places == sorted(places) and DELEGATION["auto"] not in text


def test_a_long_claude_md_is_cut_between_characters():
    text = system_prompt(DEFAULTS, claude_md="規" * CLAUDE_MD_MAX)
    assert "[cut: the file is longer]" in text and "\ufffd" not in text
    assert text.count("規") == CLAUDE_MD_MAX // 3


def test_the_task():
    assert task_prompt(Task.model_construct(title="加上登入", description="用 email")) == "# 加上登入\n\n用 email"


def test_the_projects_own_agents_become_roles():
    found = roles([agent("pm", builtin=True), agent("runner", kind="run", prompt=""), agent("writer"),
                   agent("critic", kind="check", llm={"provider": "anthropic", "model": "claude-haiku-5-5"}), agent("fake", llm="mock")])
    assert found == {
        "writer": {"description": "WRITER: duty", "prompt": "Do it."},
        "critic": {"description": "CRITIC: duty", "prompt": "Do it.", "model": "claude-haiku-5-5"},
        "fake": {"description": "FAKE: duty", "prompt": "Do it."},
    }
