"""What a session changed and writing it back: all of it or nothing, and never outside the project (AC8)."""

from __future__ import annotations

import io
import os
import stat
import tarfile

import pytest

from core.execution.workspace import WorkspaceError, collect_project_files
from core.session import changes as mod
from core.session.changes import Change, ChangesError, ChangeStore, Conflict, compare, show
from core.session.export import Export, read_export

ID = "ab" * 16
BEFORE = {"keep.txt": b"keep", "src/a.py": b"old a\n", "src/gone.py": b"gone", "dir/x": b"x", "dir/y": b"y", "file": b"f", "run.sh": b"#!old"}
AFTER = {"keep.txt": b"keep", "src/a.py": b"new a\n", "src/deep/er/new.py": b"new", "dir": b"now a file", "file/in": b"now a folder",
         "run.sh": b"#!new"}


def tree(root):
    try:
        return _tree(root)
    except FileNotFoundError:  # a folder that Docker Desktop mounts, while it is listed: look again
        return _tree(root)


def _tree(root):
    found = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        found[name] = "link" if path.is_symlink() else None if path.is_dir() else (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return found


class World:
    def __init__(self, tmp_path, before=BEFORE, after=AFTER):
        self.root, self.store = tmp_path / "projects" / "p", ChangeStore(tmp_path / "data")
        for name, data in before.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if "run.sh" in before:
            (self.root / "run.sh").chmod(0o755)
        self.changes, skipped = compare(collect_project_files(self.root), Export(files=dict(after)))
        self.summary = self.store.propose("p", ID, self.changes, skipped)

    def apply(self):
        self.store.apply("p", ID, self.root)

    def undo(self):
        self.store.undo("p", ID, self.root)

    def files(self):
        return {k: v[0] for k, v in tree(self.root).items() if v}


# -- the comparison
def tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if isinstance(data, bytes):
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
            else:
                info.type, info.linkname = data
                t.addfile(info)
    buf.seek(0)
    return buf


def test_protected_files_are_never_among_the_changes():
    names = ["tasks.yaml", "TASKS.yaml", "TODO.md", "execution.yaml", "agents/pm.md", "Agents/pm.md", "deliverables/x", "logs/x",
             ".env", ".env.local", "sub/.ENV", ".git/config", "sub/.git/hooks/pre-commit", ".GIT/config", ".git", "sub/.git",
             "TODO.md/x", "execution.yaml/x", "logs", "deliverables", ".env/x", "sub/.env.local/x", ".ala-write-1/x", "blank\u3164", "v\ufe0f",
             "node_modules/x/index.js", "a/__pycache__/x.pyc", ".git./config", "git~1/config", "trail /x", "a\u202eb", "a\\b"]
    base = {n: b"mine" for n in ("tasks.yaml", ".env", "agents/pm.md")} | {"ok.py": b"1"}
    left = read_export(tar([(f"src/{n}", b"evil") for n in names] + [("src/ok.py", b"2")]))
    changes, skipped = compare(base, left)
    assert changes == [Change("ok.py", b"1", b"2")]
    assert {"tasks.yaml", ".env", "agents", ".git", "sub/.git"} <= set(skipped)
    # What was protected and is missing is not a deletion either.
    assert compare(base, Export(files={"ok.py": b"1"})) == ([], {})


def test_a_link_in_place_of_a_file_or_a_folder_changes_nothing():
    base = {"a": b"1", "dir/b": b"2", "dir/c/d": b"3"}
    left = read_export(tar([("src/a", (tarfile.SYMTYPE, "/etc/passwd")), ("src/dir", (tarfile.SYMTYPE, "/etc")), ("src/h", (tarfile.LNKTYPE, "src/a"))]))
    changes, skipped = compare(base, left)
    assert changes == [] and set(skipped) == {"a", "dir", "h"}


def test_what_is_excluded_on_the_way_out_is_not_deleted():
    assert compare({"big.bin": b"x", "a": b"1"}, Export(files={"a": b"1"}), ["*.bin"]) == ([], {})


def test_two_names_that_differ_only_in_case():
    changes, skipped = compare({"Read.md": b"1"}, Export(files={"Read.md": b"1", "READ.md": b"2", "new": b"3", "NEW": b"4", "caf\u00e9": b"5", "cafe\u0301": b"6"}))
    assert len(changes) == 2 and len(skipped) == 3 and "READ.md" in skipped


@pytest.mark.parametrize("files", [
    {f"f{i}": b"" for i in range(mod.MAX_CHANGED + 1)}, {"big": b"x" * (mod.MAX_FILE + 1)},
    {f"f{i}": b"x" * mod.MAX_FILE for i in range(11)}])
def test_too_much_is_refused(files):
    with pytest.raises(ChangesError, match="上限"):
        compare({}, Export(files=files))


def test_too_many_links_are_refused(monkeypatch):
    monkeypatch.setattr("core.session.export.MAX_FILES", 3)
    with pytest.raises(WorkspaceError):
        read_export(tar([(f"src/l{i}", (tarfile.SYMTYPE, "x")) for i in range(4)]))


def test_what_the_user_sees():
    seen = show(Change("a.py", b"one\ntwo\nthree\n", b"one\n2\nthree\nfour"))
    assert (seen["kind"], seen["added"], seen["removed"], seen["cut"]) == ("modified", 2, 1, False)
    assert seen["lines"] == ["@@ -1,3 +1,4 @@", " one", "-two", "+2", " three", "+four", "\\ 檔案結尾沒有換行"]
    assert show(Change("b", None, b"\x89PNG\0"))["lines"] is None and show(Change("b", b"\xff", None))["lines"] is None
    assert show(Change("c", None, "ok \u202e evil\r\x1b[2J\n".encode()))["lines"][1:] == ["+ok <U+202E> evil<U+000D><U+001B>[2J"]
    big = Change("d", b"".join(b"%d\n" % i for i in range(3000)), b"".join(b"%d\n" % -i for i in range(3000)))
    assert len(show(big)["lines"]) == mod.DIFF_LINES and show(big)["cut"] and len(show(big, None)["lines"]) == 6001
    assert show(Change("e", None, b""))["lines"] == []


# -- into the project and back
def test_written_as_shown_and_undone_again(tmp_path):
    w = World(tmp_path)
    before = tree(w.root)
    assert [(f["path"], f["kind"]) for f in w.summary["files"]] == [
        ("dir", "added"), ("dir/x", "deleted"), ("dir/y", "deleted"), ("file", "deleted"), ("file/in", "added"), ("run.sh", "modified"),
        ("src/a.py", "modified"), ("src/deep/er/new.py", "added"), ("src/gone.py", "deleted")]
    w.apply()
    w.apply()  # twice is fine
    assert w.files() == AFTER and w.store.state("p", ID) == "applied"
    assert stat.S_IMODE((w.root / "run.sh").stat().st_mode) == 0o755
    w.undo()
    after = tree(w.root)
    assert after == before  # with the modes, and without the folders that were made
    with pytest.raises(ChangesError):
        w.apply()


def test_a_name_that_only_changes_its_case(tmp_path):
    w = World(tmp_path, {"Readme.md": b"1", "x": b"x"}, {"README.md": b"1", "x": b"x"})
    w.apply()
    assert os.listdir(w.root) in (["README.md", "x"], ["x", "README.md"])
    w.undo()
    assert "Readme.md" in os.listdir(w.root)


def change(w, path, data=b"theirs"):
    target = w.root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


CONFLICTS = {
    "edited": (lambda w: change(w, "src/a.py"), "src/a.py"),
    "same size": (lambda w: change(w, "src/a.py", b"OLD a\n"), "src/a.py"),
    "deleted": (lambda w: (w.root / "src/a.py").unlink(), "src/a.py"),
    "edited what goes": (lambda w: change(w, "src/gone.py"), "src/gone.py"),
    "new one is there": (lambda w: change(w, "src/deep/er/new.py"), "src/deep/er/new.py"),
    "a file more in a folder that goes": (lambda w: change(w, "dir/z"), "dir"),
    "a link instead of the file": (lambda w: ((w.root / "src/a.py").rename(w.root / "real"), (w.root / "src/a.py").symlink_to("../real")), "src/a.py"),
    "a link instead of a folder": (lambda w: ((w.root / "src").rename(w.root.parent / "out"), (w.root / "src").symlink_to("../out")), "src/a.py"),
    "a link on the way to a new file": (lambda w: ((w.root.parent / "o").mkdir(), (w.root / "src/deep").symlink_to("../../o")), "src/deep/er/new.py"),
}


@pytest.mark.parametrize("name", CONFLICTS)
def test_a_conflict_writes_nothing(tmp_path, name):
    w = World(tmp_path)
    does, path = CONFLICTS[name]
    does(w)
    before = tree(w.root.parent)
    with pytest.raises(Conflict) as e:
        w.apply()
    assert path in e.value.paths and tree(w.root.parent) == before and w.store.state("p", ID) == "proposed"


def test_no_undo_over_later_work(tmp_path):
    w = World(tmp_path)
    w.apply()
    change(w, "src/a.py")
    before = tree(w.root)
    with pytest.raises(Conflict):
        w.undo()
    assert tree(w.root) == before and w.store.state("p", ID) == "applied"


class Killed(BaseException):
    """Nothing gets to clean up, as when the process dies."""


def steps(monkeypatch, at, error):
    seen = []

    def step(what):
        seen.append(what)
        if len(seen) == at:
            raise error

    monkeypatch.setattr(mod, "_step", step)
    return seen


def count_steps(tmp_path, monkeypatch, does):
    w = World(tmp_path / "count")
    if does == "undo":
        w.apply()
    seen = steps(monkeypatch, 0, None)
    getattr(w, does)()
    return len(seen)


@pytest.mark.parametrize("does", ["apply", "undo"])
@pytest.mark.parametrize("error", [Killed(), OSError(28, "disk full")], ids=["killed", "disk full"])
def test_cut_off_at_any_step_it_is_all_or_nothing(tmp_path, monkeypatch, does, error):
    total = count_steps(tmp_path, monkeypatch, does)
    assert total > 20
    outcomes = set()
    for at in range(1, total + 1):
        monkeypatch.setattr(mod, "_step", lambda what: None)
        w = World(tmp_path / str(at))
        if does == "undo":
            w.apply()
        old, state = tree(w.root), w.store.state("p", ID)
        steps(monkeypatch, at, error)
        try:
            getattr(w, does)()
        except Killed:
            pass
        except (ChangesError, OSError):
            assert not isinstance(error, Killed)
        else:  # only the tidying failed
            left = {k: v for k, v in w.files().items() if not k.startswith(".ala-")}
            assert left == (AFTER if does == "apply" else BEFORE)
            monkeypatch.setattr(mod, "_step", lambda what: None)
            w.store.recover("p", w.root)
            assert not list(w.root.glob(".ala-*"))
            continue
        monkeypatch.setattr(mod, "_step", lambda what: None)
        if isinstance(error, Killed):
            again = ChangeStore(tmp_path / str(at) / "data")
            again.recover("p", w.root)
            assert again.recover("p", w.root) == []
            if again.state("p", ID) != state:  # it was finished, only not tidied
                assert w.files() == (AFTER if does == "apply" else BEFORE) and not list(w.root.glob(".ala-*"))
                continue
            w.store = again
        assert {k: v for k, v in tree(w.root).items() if v} == {k: v for k, v in old.items() if v}, at
        assert not list(w.root.glob(".ala-*")) and w.store.state("p", ID) == state
        getattr(w, does)()  # and it can still be done
        outcomes.add(w.store.state("p", ID))
    assert outcomes == {"applied" if does == "apply" else "undone"}


def test_cut_off_again_while_it_is_put_back(tmp_path, monkeypatch):
    for at in range(1, 200):
        monkeypatch.setattr(mod, "_step", lambda what: None)
        w = World(tmp_path / str(at))
        old = w.files()
        steps(monkeypatch, 18, Killed())
        with pytest.raises(Killed):
            w.apply()
        steps(monkeypatch, at, Killed())
        try:
            w.store.locks.clear()
            w.store.recover("p", w.root)
        except Killed:
            monkeypatch.setattr(mod, "_step", lambda what: None)
            w.store.locks.clear()
            w.store.recover("p", w.root)
        else:
            assert at > 5
            break
        assert w.files() == old, at
    assert w.files() == old


def test_what_others_changed_after_the_crash_stays(tmp_path, monkeypatch):
    w = World(tmp_path)
    seen = steps(monkeypatch, 0, None)
    monkeypatch.setattr(mod, "_step", lambda what: seen.append(what) or (_ for _ in ()).throw(Killed()) if what.endswith("to src/deep/er/new.py") else None)
    with pytest.raises(Killed):
        w.apply()
    monkeypatch.setattr(mod, "_step", lambda what: None)
    change(w, "src/a.py", b"typed after the crash")
    ChangeStore(tmp_path / "data").recover("p", w.root)
    assert w.files() == BEFORE | {"src/a.py": b"typed after the crash"}


def test_only_the_last_ones_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "KEEP", 2)
    store, root = ChangeStore(tmp_path / "data"), tmp_path / "p"
    root.mkdir()
    for i in range(5):
        id = f"{i}" * 32
        store.save_base("p", id, {"a": b""})
        store.propose("p", id, [Change(f"f{i}", None, b"x")], {})
        if i % 2 == 0:
            store.apply("p", id, root)
        os.utime(tmp_path / "data" / "p" / id, (i, i))
    store.tidy("p", ["0" * 32])
    assert [bool(store.proposal("p", f"{i}" * 32)) for i in range(5)] == [True] * 5
    assert store.base("p", "0" * 32) and not store.base("p", "1" * 32)
    store.tidy("p", [])
    assert [bool(store.proposal("p", f"{i}" * 32)) for i in range(5)] == [False, True, True, True, True]


def test_the_names_of_old_files_outlive_the_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "KEEP", 0)
    store, root = ChangeStore(tmp_path / "data"), tmp_path / "p"
    root.mkdir()
    (root / "a.ala-old-1").write_text("old")
    for id in ("0" * 32, "1" * 32):
        store.propose("p", id, [Change("f", None, b"x")], {})
    (tmp_path / "data/p" / ("0" * 32) / "beside.json").write_text('["a.ala-old-1"]')
    store.tidy("p", [])
    assert store.beside("p", "0" * 32, root) == ["a.ala-old-1"] and store.proposal("p", "0" * 32) is None
    assert not (tmp_path / "data/p" / ("1" * 32)).exists()


# -- somebody saves while it is written (gate C) -----------------------------------------------------
def does_at(monkeypatch, start, does):
    """``does()`` once, right before the first step that starts so."""

    done = []

    def step(what):
        if what.startswith(start) and not done:
            done.append(what)
            does()

    monkeypatch.setattr(mod, "_step", step)
    return done


def write_later(w, path):
    (w.root / path).parent.mkdir(parents=True, exist_ok=True)
    (w.root / path).write_bytes(b"typed just now")


@pytest.mark.parametrize("at", ["move src/a.py to", "move src/gone.py to", "move run.sh to"])
@pytest.mark.parametrize("path", ["src/a.py", "src/gone.py", "src/deep/er/new.py"])
def test_an_edit_during_the_write_is_kept(tmp_path, monkeypatch, at, path):
    w = World(tmp_path)
    assert does_at(monkeypatch, at, lambda: write_later(w, path)) == []
    with pytest.raises(Conflict):
        w.apply()
    assert w.files() == BEFORE | {path: b"typed just now"} and not list(w.root.glob(".ala-*")) and w.store.state("p", ID) == "proposed"


def test_an_editor_that_has_the_old_file_open(tmp_path, monkeypatch):
    w = World(tmp_path)
    with open(w.root / "src/a.py", "r+b") as editor:
        def save():
            editor.write(b"NEW LINE")
            editor.flush()

        seen = []

        def step(what):
            if what.endswith("to src/a.py") and not seen:
                seen.append(what)
                save()

        monkeypatch.setattr(mod, "_step", step)
        with pytest.raises(Conflict):
            w.apply()
    assert seen and w.files() == BEFORE | {"src/a.py": b"NEW LINE"}


def test_a_file_system_without_hard_links(tmp_path, monkeypatch):
    def link(*args, **kwargs):
        raise OSError(1, "not permitted")

    monkeypatch.setattr(os, "link", link)
    w = World(tmp_path)
    before = tree(w.root)
    w.apply()
    assert w.files() == AFTER
    w.undo()
    assert tree(w.root) == before


def test_somebody_elses_file_with_the_name_in_the_other_case(tmp_path):
    w = World(tmp_path, {"Read.md": b"1"}, {"read.md": b"1"})
    if (w.root / "read.md").exists():
        pytest.skip("one file here, whatever the case")
    change(w, "read.md")
    with pytest.raises(Conflict):
        w.apply()
    assert w.files() == {"Read.md": b"1", "read.md": b"theirs"}


def test_when_putting_back_fails_too_the_user_is_told_and_can_try_again(tmp_path, monkeypatch):
    w = World(tmp_path)
    broken = [False]

    def step(what):
        broken[0] = broken[0] or what.endswith("to src/a.py")
        if broken[0]:
            raise OSError(28, "disk full")

    monkeypatch.setattr(mod, "_step", step)
    with pytest.raises(ChangesError, match="還沒有完全還原"):
        w.apply()
    monkeypatch.setattr(mod, "_step", lambda what: None)
    w.apply()
    assert w.files() == AFTER and w.store.state("p", ID) == "applied"


def test_an_approval_taken_back_is_asked_for_again(tmp_path):
    w = World(tmp_path)
    before = tree(w.root)
    w.apply()
    w.store.retract("p", ID, w.root)
    assert tree(w.root) == before and w.store.state("p", ID) == "proposed" and w.store.recover("p", w.root) == [ID]
    w.apply()
    assert w.store.recover("p", w.root) == []


def test_the_base_of_a_session_at_work_stays(tmp_path):
    store = ChangeStore(tmp_path)
    store.save_base("p", ID, {"a": b""})
    store.at_work.add(ID)
    store.tidy("p", [])
    assert store.base("p", ID) == {"a": b""}


def test_blank_characters_are_named():
    assert show(Change("a", None, "x\u3164\u2800\ufe0f = 1\n".encode()))["lines"][1] == "+x<U+3164><U+2800><U+FE0F> = 1"


@pytest.mark.parametrize("does", ["apply", "undo"])
def test_a_mount_that_says_for_a_moment_that_something_is_not_there(tmp_path, monkeypatch, does):
    """Seen on folders of a Mac in Docker Desktop: nothing may be taken for put back that is not."""

    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    real = mod._Folder.look
    for wrong in range(1, 60):
        w = World(tmp_path / str(wrong))
        if does == "undo":
            w.apply()
        old, calls = w.files(), []

        def step(what):
            if what.startswith("state") and "doing" not in what:
                calls.append(0)
                raise OSError(28, "disk full")  # all is written: put it back

        def look(self, path):
            if calls:
                calls.append(path)
                if len(calls) == wrong:
                    return None
            return real(self, path)

        monkeypatch.setattr(mod, "_step", _once(step))
        monkeypatch.setattr(mod._Folder, "look", look)
        with pytest.raises(ChangesError):
            getattr(w, does)()
        monkeypatch.setattr(mod._Folder, "look", real)
        monkeypatch.setattr(mod, "_step", lambda what: None)
        assert w.files() == old, wrong


def _once(step):
    done = []

    def guarded(what):
        if not done:
            try:
                step(what)
            except OSError:
                done.append(1)
                raise

    return guarded


@pytest.mark.parametrize("before, after", [({"a": b"1", "d/b": b"2"}, {}), ({}, {"a": b"1", "d/b": b"2"})], ids=["only deleted", "only added"])
def test_changes_of_one_kind(tmp_path, before, after):
    w = World(tmp_path, {"k": b"", **before}, {"k": b"", **after})
    old = tree(w.root)
    w.apply()
    assert w.files() == {"k": b"", **after}
    w.undo()
    assert tree(w.root) == old


@pytest.mark.parametrize("does", ["apply", "undo"])
def test_a_change_of_case_cut_off_at_any_step(tmp_path, monkeypatch, does):
    """On a disk that ignores case both names are one file, and here even with the same content."""

    for at in range(1, 60):
        monkeypatch.setattr(mod, "_step", lambda what: None)
        w = World(tmp_path / str(at), {"Read.md": b"1", "b": b"old"}, {"read.md": b"1", "b": b"new"})
        if does == "undo":
            w.apply()
        old = os.listdir(w.root)
        seen = steps(monkeypatch, at, Killed())
        try:
            getattr(w, does)()
        except Killed:
            pass
        monkeypatch.setattr(mod, "_step", lambda what: None)
        w.store = ChangeStore(tmp_path / str(at) / "data")
        state = w.store.state("p", ID)
        w.store.recover("p", w.root)
        if state == ("proposed" if does == "apply" else "applied"):
            assert sorted(os.listdir(w.root)) == sorted(old), at
        getattr(w, does)()
        assert sorted(os.listdir(w.root)) == (["b", "read.md"] if does == "apply" else ["Read.md", "b"]), at
        if len(seen) < at:
            break
    assert at > 12


@pytest.mark.parametrize("path, content", [("src/a.py", AFTER["src/a.py"]), ("src/deep/er/new.py", AFTER["src/deep/er/new.py"])])
def test_somebody_makes_the_same_change_meanwhile(tmp_path, monkeypatch, path, content):
    w = World(tmp_path)

    def does():
        (w.root / path).parent.mkdir(parents=True, exist_ok=True)
        (w.root / path).write_bytes(content)

    does_at(monkeypatch, "stage new-4", does)
    with pytest.raises(Conflict):
        w.apply()
    assert w.files() == BEFORE | {path: content} and not list(w.root.glob(".ala-*"))
    assert "doing" not in w.store._read_state("p", ID)


def test_only_our_own_staging_folders_are_removed(tmp_path):
    w = World(tmp_path)
    w.apply()
    stage = w.store._read_state("p", ID)["stage"]
    for name in (stage, ".ala-write-mine"):
        (w.root / name).mkdir()
        (w.root / name / "old-0").write_bytes(b"")
    (w.root / ".ala-write-file").write_bytes(b"")
    w.store.recover("p", w.root)
    assert sorted(x.name for x in w.root.glob(".ala-*")) == [".ala-write-file", ".ala-write-mine"]
    assert w.store.recover("p", tmp_path / "gone") == []


@pytest.mark.parametrize("killed", [True, False])
@pytest.mark.parametrize("before, after, theirs, at", [
    ({"config": b"old", "z": b"1"}, {"config/a": b"new", "z": b"2"}, "config/cache.tmp", "move z to"),
    ({"dir/x": b"old", "z": b"1"}, {"dir": b"new", "z": b"2"}, "dir", "to dir")], ids=["now a folder", "now a file"])
def test_an_old_file_that_has_lost_its_place_is_kept_beside_it(tmp_path, monkeypatch, killed, before, after, theirs, at):
    w = World(tmp_path, before, after)

    def step(what):
        if (what.startswith(at) or what.endswith(at)) and not (w.root / theirs).is_file():
            write_later(w, theirs)
            if killed:
                raise Killed
            write_later(w, "z")

    monkeypatch.setattr(mod, "_step", step)
    if killed:
        with pytest.raises(Killed):
            w.apply()
        ChangeStore(tmp_path / "data").recover("p", w.root)
    else:
        with pytest.raises(Conflict, match=r"另存為：\S+\.ala-old-"):
            w.apply()
    files = w.files()
    assert files.pop(theirs) == b"typed just now" and files.pop("z") == (b"1" if killed else b"typed just now")
    ((name, content),) = files.items()
    assert ".ala-old-" in name and content == b"old" and not list(w.root.glob(".ala-*"))
    store = ChangeStore(tmp_path / "data")
    assert store.beside("p", ID, w.root) == [name]
    store.propose("p", ID, w.store.proposal("p", ID)[0], {})  # a further round does not forget it
    assert store.beside("p", ID, w.root) == [name]
    (w.root / name).unlink()
    assert store.beside("p", ID, w.root) == []


def test_the_name_of_a_kept_file_is_not_lost_in_a_second_crash(tmp_path, monkeypatch):
    for second in range(1, 40):
        monkeypatch.setattr(mod, "_step", lambda what: None)
        w = World(tmp_path / str(second), {"config": b"old", "z": b"1"}, {"config/a": b"new", "z": b"2"})

        def step(what):
            if what.startswith("move z to"):
                write_later(w, "config/cache.tmp")
                raise Killed

        monkeypatch.setattr(mod, "_step", step)
        with pytest.raises(Killed):
            w.apply()
        seen = steps(monkeypatch, second, Killed())
        try:
            ChangeStore(tmp_path / str(second) / "data").recover("p", w.root)
        except Killed:
            pass
        monkeypatch.setattr(mod, "_step", lambda what: None)
        store = ChangeStore(tmp_path / str(second) / "data")
        store.recover("p", w.root)
        kept = [name for name in w.files() if ".ala-old-" in name]
        assert len(kept) == 1 and store.beside("p", ID, w.root) == kept, second
        if len(seen) < second:
            break
    assert second > 5


def test_cut_off_twice(tmp_path, monkeypatch):
    """The write at one step, putting it back at another: a second try must not take what is back for ours."""

    before = {"Read.md": b"1", "b": b"old", "d/x": b"x", "e": b"e"}
    after = {"read.md": b"1", "b": b"new", "d": b"file", "e/y": b"y", "n": b"n"}
    runs = 0
    for first in (8, 11, 14, 17, 20, 23, 26):
        for second in range(1, 40):
            monkeypatch.setattr(mod, "_step", lambda what: None)
            w = World(tmp_path / f"{first}-{second}", before, after)
            steps(monkeypatch, first, Killed())
            try:
                w.apply()
            except Killed:
                pass
            seen = steps(monkeypatch, second, Killed())
            try:
                ChangeStore(tmp_path / f"{first}-{second}" / "data").recover("p", w.root)
            except Killed:
                pass
            monkeypatch.setattr(mod, "_step", lambda what: None)
            w.store = ChangeStore(tmp_path / f"{first}-{second}" / "data")
            w.store.recover("p", w.root)
            assert w.files() == (after if w.store.state("p", ID) == "applied" else before), (first, second)
            w.apply()
            assert w.files() == after and not list(w.root.glob(".ala-*")), (first, second)
            runs += 1
            if len(seen) < second:
                break
    assert runs > 60


def test_an_empty_folder_is_not_in_the_way_of_putting_back(tmp_path, monkeypatch):
    w = World(tmp_path, {"cfg": b"old", "z": b"1"}, {"z": b"2"})

    def step(what):
        if what.startswith("move z to") and not (w.root / "cfg").exists():
            (w.root / "cfg").mkdir()
            raise Killed

    monkeypatch.setattr(mod, "_step", step)
    with pytest.raises(Killed):
        w.apply()
    ChangeStore(tmp_path / "data").recover("p", w.root)
    assert w.files() == {"cfg": b"old", "z": b"1"}


def test_two_edits_of_one_file_are_both_kept(tmp_path, monkeypatch):
    w = World(tmp_path, {"a": b"old", "z": b"1"}, {"a": b"new", "z": b"2"})

    def step(what):
        if what.startswith("move z to") and not done:
            done.append(1)
            next(w.root.glob(".ala-write-*/old-0")).write_bytes(b"through an open handle")
            write_later(w, "a")

    done = []
    monkeypatch.setattr(mod, "_step", step)
    with pytest.raises(Conflict):
        w.apply()
    (name,) = w.store.beside("p", ID, w.root)
    assert w.files() == {"a": b"typed just now", "z": b"1", name: b"through an open handle"}


def test_only_the_last_commands_are_kept_and_they_outlive_the_changes(tmp_path):
    store = ChangeStore(tmp_path / "data")
    for i in range(mod.KEEP + 2):
        store.propose("p", f"{i:032d}", [], {})
        store.save_commands("p", f"{i:032d}", 1, {"lead": [str(n) for n in range(mod.COMMANDS + 5)]})
    store.tidy("p", [])
    for i in range(mod.KEEP + 2):
        kept = store.commands("p", f"{i:032d}")["lead"]
        assert len(kept) == mod.COMMANDS and kept[-1] == {"turn": 1, "command": str(mod.COMMANDS + 4)}
    assert sum(store.proposal("p", f"{i:032d}") is None for i in range(mod.KEEP + 2)) == 2
    assert store.commands("p", "f" * 32) == {}
