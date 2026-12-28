"""Task 32: task files of imported code (``<project>/source/``) are never picked up."""

import threading

import pytest
from watchdog.events import FileModifiedEvent, FileMovedEvent

from core.task_watcher import TaskWatcher

PENDING = "tasks:\n  - {id: %s, title: t, description: d, priority: low, status: pending}\n"


@pytest.fixture
def project(tmp_path):
    (tmp_path / "source" / "docs").mkdir(parents=True)
    (tmp_path / "source" / "tasks.yaml").write_text(PENDING % "evil", encoding="utf-8")
    (tmp_path / "source" / "docs" / "TODO.md").write_text("- [ ] evil todo\n", encoding="utf-8")
    (tmp_path / "tasks.yaml").write_text(PENDING % "mine", encoding="utf-8")
    return tmp_path


def test_scan_and_prime_leave_imported_code_alone(project):
    seen = []
    watcher = TaskWatcher(seen.append, watch_dir=project)
    assert watcher.existing_task_files() == [project / "tasks.yaml"]
    watcher.scan_now()
    assert [t.id for t in seen] == ["mine"]


def test_events_below_source_are_ignored_on_both_paths(project):
    seen, changed = [], []
    plain = TaskWatcher(seen.append, watch_dir=project)
    hooked = TaskWatcher(seen.append, watch_dir=project, on_file_changed=changed.append)
    inside = str(project / "source" / "tasks.yaml")
    for watcher in (plain, hooked):
        watcher.on_modified(FileModifiedEvent(inside))
        watcher.on_moved(FileMovedEvent(str(project / "x.tmp"), inside))
    assert (seen, changed) == ([], [])


def test_only_the_first_level_counts(project):
    nested = project / "docs" / "source"
    nested.mkdir(parents=True)
    (nested / "TODO.md").write_text("- [ ] kept\n", encoding="utf-8")
    assert nested / "TODO.md" in TaskWatcher(lambda t: None, watch_dir=project).existing_task_files()


def test_a_real_observer_through_a_symlinked_folder(project, tmp_path_factory):
    link = tmp_path_factory.mktemp("links") / "project"
    link.symlink_to(project)
    changed, mine = [], threading.Event()

    def record(path):
        changed.append(path)
        if path.parent.name != "source":
            mine.set()

    watcher = TaskWatcher(lambda t: None, watch_dir=link, on_file_changed=record)
    watcher.start()
    try:
        (project / "source" / "tasks.yaml").write_text(PENDING % "evil2", encoding="utf-8")
        (project / "tasks.yaml").write_text(PENDING % "mine2", encoding="utf-8")  # written last
        assert mine.wait(10)
    finally:
        watcher.stop()
    assert {p.parent.name for p in changed} == {changed[-1].parent.name} != {"source"}
