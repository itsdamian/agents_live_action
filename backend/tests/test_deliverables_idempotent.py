"""Deliverables with a fixed sequence number (plan section 12, phase 2b; Task 52)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import config
from core.deliverables import (
    last_sequence,
    list_deliverables,
    read_station_outputs,
    sequence_of,
    write_deliverable,
    write_deliverable_at,
)
from core.stores.memory import InMemoryTaskRepository
from tests.hud_harness import make_orchestrator_with_repo
from tests.pipeline_harness import QA_FAIL_REPORT, ScriptedClient, deliverable_names, make_project, make_task

TWO_BLOCKS = "v1\n```python\nprint(1)\n```\n```go\npackage a\n```\n"
ONE_BLOCK = "v2\n```python\nprint(2)\n```\n"


def names(root):
    return [p.name for p in list_deliverables(root, "t")]


def test_writing_the_same_pass_twice_adds_no_file(tmp_path):
    first = write_deliverable_at(tmp_path, "t", "SWE_agent", TWO_BLOCKS, 2)
    assert write_deliverable_at(tmp_path, "t", "SWE_agent", TWO_BLOCKS, 2) == first
    assert names(tmp_path) == ["02_SWE_agent.md", "02_SWE_agent_1.py", "02_SWE_agent_2.go"]


def test_the_second_write_replaces_the_first_and_only_its_own_files(tmp_path):
    write_deliverable_at(tmp_path, "t", "PM_agent", "spec", 1)
    write_deliverable_at(tmp_path, "t", "SWE_agent", TWO_BLOCKS, 2)
    write_deliverable_at(tmp_path, "t", "SWE_agent_x", "someone else", 2)
    write_deliverable_at(tmp_path, "t", "SWE_agent", ONE_BLOCK, 2)
    # No code block of the first answer is left over.
    assert names(tmp_path) == ["01_PM_agent.md", "02_SWE_agent.md", "02_SWE_agent_1.py", "02_SWE_agent_x.md"]
    assert read_station_outputs(tmp_path, "t") == {"pm_output": "spec", "swe_output": ONE_BLOCK}


def test_a_failed_rewrite_keeps_the_first_answer(tmp_path, monkeypatch):
    write_deliverable_at(tmp_path, "t", "SWE_agent", TWO_BLOCKS, 2)
    original = Path.write_text

    def full_disk(self, text, *args, **kwargs):
        if "SWE_agent_1" in self.name:
            raise OSError("No space left on device")
        return original(self, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", full_disk)
    with pytest.raises(OSError, match="No space"):
        write_deliverable_at(tmp_path, "t", "SWE_agent", ONE_BLOCK, 2)
    assert names(tmp_path) == ["02_SWE_agent.md", "02_SWE_agent_1.py", "02_SWE_agent_2.go"]
    assert read_station_outputs(tmp_path, "t") == {"swe_output": TWO_BLOCKS}


def test_leftovers_of_a_write_cut_off_by_a_crash_go_with_the_next_one(tmp_path):
    (tmp_path / "deliverables" / "t").mkdir(parents=True)
    (tmp_path / "deliverables" / "t" / ".02_SWE_agent_2.go.tmp").write_text("half", encoding="utf-8")
    write_deliverable_at(tmp_path, "t", "SWE_agent", ONE_BLOCK, 2)
    assert names(tmp_path) == ["02_SWE_agent.md", "02_SWE_agent_1.py"]


def test_the_names_are_the_ones_write_deliverable_gives(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for n, (agent, text) in enumerate([("PM_agent", "spec"), ("SWE_agent", TWO_BLOCKS), ("QA_agent", "ok")], start=1):
        assert last_sequence(b, "t") == n - 1
        write_deliverable(a, "t", agent, text)
        write_deliverable_at(b, "t", agent, text, n)
    assert names(a) == names(b)


def test_sequence_of():
    assert [sequence_of(p) for p in ("deliverables/t/07_SWE_agent_1.py", "112_x.md", "x.md")] == [7, 112, 0]


@pytest.mark.skipif(config.get_pipeline_engine() != "langgraph", reason="DB mode numbering is the graph engine's")
def test_db_mode_reworks_and_reruns_keep_counting_and_match_file_mode(tmp_path):
    """The names of a rework and of a second run are the ones file mode gives."""

    async def two_runs(root, repo):
        task = make_task()
        root.mkdir()
        project = make_project(root, [task])
        if repo is not None:
            await repo.insert_if_absent(project.name, task, source="yaml")
        qa = ScriptedClient("Quality Assurance", "QA_agent", [QA_FAIL_REPORT])
        orch, _ = make_orchestrator_with_repo(project, engine="langgraph", task_repo=repo, qa_client=qa)
        await orch.process_task(task)
        first = deliverable_names(project, task.id)
        again = make_task()
        await orch.process_task(again)
        return first, deliverable_names(project, task.id)

    file_mode = asyncio.run(two_runs(tmp_path / "file", None))
    db_mode = asyncio.run(two_runs(tmp_path / "db", InMemoryTaskRepository()))
    assert db_mode == file_mode
    assert len(db_mode[0]) < len(db_mode[1])  # the second run added its own files
