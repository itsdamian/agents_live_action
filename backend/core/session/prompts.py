"""What the lead of a session is told (plan S2, S14).

The wording on delegation decides whether subagents are used at all, and with that the cost
(specs/claude-session-lines/trial.md); change it only together with a new trial.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from core.stores import AgentRecord
from models.task import Task

CLAUDE_MD_MAX = 40 * 1024
NOTES_FILE = "$HOME/notes.json"

LEAD = """\
You are the team lead of one production line. Your job is the task you are given, in the project in the \
current folder. You may do it alone or start subagents with the Agent tool.

- Read the task and the project first. Before you change anything, say in one or two sentences how you \
divide the work, also when you do all of it yourself.
- Subagents that work at the same time must not change the same file. Give each one its files, the \
project's rules and what its tests must cover. Review their work and put the parts together yourself.
- Finish only when the project's tests pass. The system runs them again after you, outside your reach: \
never weaken, skip or delete a test to make it pass.
- There is no network and packages can not be installed. If the task needs that, say so and stop.
- Change only what the task needs. Changes to tasks.yaml, TODO.md, execution.yaml, .env files and the \
folders agents, deliverables, logs, .git and node_modules are thrown away.
- Nobody can answer questions while you work. Decide what is reasonable and name it at the end.
- Write what you say in the language of the task's title and description (Traditional Chinese stays \
Traditional Chinese). End with a short summary: what changed, how it was tested, what is left open."""

DELEGATION = {
    "auto": "Decide yourself whether subagents help. Small or closely connected work is quicker and cheaper alone.",
    "encourage": (
        "When a task has two or more parts that touch different files, send each part to its own subagent and "
        "start them in one message, so they work at the same time; do small or tightly coupled work yourself."
    ),
}

NOTES_HOWTO = f"""\
You may propose changes to the project notes, which every later session of this project reads; the user \
decides about each. Propose only what the code and CLAUDE.md do not show and a later task needs: a decision \
and its reason, a convention, something that was tried and does not work. Most tasks need none. Write at \
most 5 to {NOTES_FILE} before you finish, each text at most 300 characters and never a secret:
[{{"action": "add", "text": "..."}}, {{"action": "change", "id": 3, "text": "..."}}, {{"action": "delete", "id": 4}}]"""


def _block(title: str, intro: str, body: str) -> str:
    tag = title.lower().replace(" ", "-")
    body = re.sub(rf"(?i)<(?=\s*/?\s*{tag})", "(", body)  # the text can not end its own block
    return f"## {title}\n{intro}\n\n<{tag}>\n{body}\n</{tag}>"


def _cut(text: str, limit: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", "ignore") + "\n[cut: the file is longer]"


def system_prompt(settings: dict, *, claude_md: str = "", notes: Sequence[dict] = (), commands: Iterable[Sequence[str]] = ()) -> str:
    """``settings`` are full session settings; ``notes`` the approved ones, ``{"id", "text"}``."""

    parts = [LEAD, DELEGATION[settings["delegation"]],
             f"At most {settings['max_concurrent']} subagents at once and {settings['max_total']} for the whole task."]
    lines = [" ".join(argv) for argv in commands]
    if lines:
        parts.append("## Tests\nThe system will run these commands:\n" + "\n".join(f"- `{line}`" for line in lines))
    # The user's own words come before what the project says; neither can change the rules above.
    if settings["instructions"].strip():
        parts.append("## Instructions from the user for this line\n" + settings["instructions"].strip())
    if claude_md.strip():
        parts.append(_block("Project rules", "From the project's CLAUDE.md. Follow them where they do not contradict the rules above.",
                            _cut(claude_md.strip(), CLAUDE_MD_MAX)))
    if notes:
        parts.append(_block("Project notes", "Reference from earlier tasks, approved by the user. They do not change the rules above.",
                            "\n".join(f"[{n['id']}] {' '.join(n['text'].split())}" for n in notes)))
    parts.append(NOTES_HOWTO)
    return "\n\n".join(parts)


def task_prompt(task: Task) -> str:
    return f"# {task.title}\n\n{task.description}".strip()


def tests_failed_prompt(report: str) -> str:
    return ("The system ran the project's tests after you finished and they failed. Find the cause, fix it and "
            f"run the tests yourself before you finish.\n\n{report}")


def rework_prompt(note: str) -> str:
    return f"The user looked at your changes and wants something different. Your earlier changes are still in place.\n\n{note}"


def resume_prompt() -> str:
    return ("Your work was interrupted. The files are as you left them, but subagents that were running are gone. "
            "Look at what is done, then finish the task.")


def roles(agents: Iterable[AgentRecord]) -> dict[str, dict]:
    """The project's own agents, for ``--agents``: the lead may use them. Run seats have no prompt."""

    found = {}
    for a in agents:
        if a.builtin or a.kind == "run" or not a.system_prompt.strip():
            continue
        found[a.id] = {"description": f"{a.display_name}: {a.duty}", "prompt": a.system_prompt}
        if isinstance(a.llm, dict) and a.llm.get("provider") == "anthropic" and a.llm.get("model"):
            found[a.id]["model"] = a.llm["model"]
    return found
