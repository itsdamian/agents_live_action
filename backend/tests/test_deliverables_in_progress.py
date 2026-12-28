"""A deliverable that is being written is not listed (it is written aside, then moved into place)."""

import os
from pathlib import Path

from core import deliverables
from core.deliverables import list_deliverables, write_deliverable_at


def test_a_file_being_written_is_not_listed(tmp_path, monkeypatch):
    seen = []
    replace = os.replace

    def look_then_replace(source, target):
        assert Path(source).is_file()
        seen.append([p.name for p in list_deliverables(tmp_path, "task-001")])
        replace(source, target)

    monkeypatch.setattr(deliverables.os, "replace", look_then_replace)
    write_deliverable_at(tmp_path, "task-001", "PM_agent", "spec", 1)
    write_deliverable_at(tmp_path, "task-001", "PM_agent", "spec again", 1)
    assert seen == [[], ["01_PM_agent.md"]]
    assert [p.name for p in list_deliverables(tmp_path, "task-001")] == ["01_PM_agent.md"]
