"""What a session changed, and writing it into the project: all of it or nothing (plan S9).

``ChangeStore`` keeps one folder per session where no session can reach it::

    <root>/<project>/<session>/base.tar      the project as the session got it
                               proposal.tar  old/<path> and new/<path> of each changed file, skipped.json
                               state.json    proposed -> applied -> undone; ``doing`` while files are replaced
                               beside.json   where old files are kept that could not go back to their place
                               commands.json what each agent ran in the shell, by agent

Before the first file is touched ``doing`` is on the disk, with the old contents beside it. So whatever
happens, the project can be put back: at once after an error, by :meth:`ChangeStore.recover` after a crash.
"""

from __future__ import annotations

import difflib
import errno
import hashlib
import json
import logging
import os
import secrets
import shutil
import stat
import tarfile
import threading
import time
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from core.execution.workspace import build_tar
from core.session.export import STAGE, Export, _refused, visible

logger = logging.getLogger(__name__)

MAX_CHANGED = 200
MAX_FILE = 512 * 1024
MAX_TOTAL = 5 * 1024 * 1024
PUT_BACK_TRIES = 3
READY = "ready"
KEEP = 20  # per project: sessions that were written back, and as many that were not
COMMANDS = 200  # per agent: the last ones
DIFF_LINES = 1500  # per file, unless one file is asked for
STAYS = ("beside.json", "commands.json")
MAX_COMPARED = 1_000_000  # old lines x new lines; beyond it a file is shown as replaced


class ChangesError(Exception):
    """The changes can not be used; the message is for the user."""


class Outdated(ChangesError):
    """The user decided about changes that are not the latest."""


class _Stuck(Exception):
    """A write that was cut off could not be undone yet; ``doing`` stays on the disk."""


class Conflict(ChangesError):
    """The project is not any more as the session saw it. Nothing was written."""

    def __init__(self, paths: list[str], note: str = "") -> None:
        super().__init__("這些檔案又被改過，沒有寫入任何內容：" + "、".join(paths[:5]) + ("…" if len(paths) > 5 else "") + note)
        self.paths = paths


@dataclass(frozen=True)
class Change:
    path: str
    old: bytes | None  # None: no such file
    new: bytes | None

    @property
    def kind(self) -> str:
        return "added" if self.old is None else "deleted" if self.new is None else "modified"

    def reversed(self) -> Change:
        return Change(self.path, self.new, self.old)


def _key(path: str) -> str:
    """Equal for two paths that are one file on macOS or Windows."""

    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def _parents(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def compare(base: dict[str, bytes], left: Export, exclude: list[str] | None = None) -> tuple[list[Change], dict[str, str]]:
    """The changes from ``base`` to what the session left, and what is not taken over and why."""

    skipped = dict(left.skipped)
    changes = [
        Change(path, old, None) for path, old in base.items()
        # Not there is not the same as not allowed back or replaced by a link.
        if path not in left.files and not _refused(path, exclude or []) and not left.links & {path, *_parents(path)}]
    taken = {_key(path) for path in left.files if path in base}
    for path in sorted(left.files):
        if path in base:
            if left.files[path] != base[path]:
                changes.append(Change(path, base[path], left.files[path]))
        elif _key(path) in taken:
            skipped[path] = "和另一個檔案只差大小寫"
        else:
            taken.add(_key(path))
            changes.append(Change(path, None, left.files[path]))
    sizes = [len(c.new or b"") for c in changes]
    if len(changes) > MAX_CHANGED or sum(sizes) > MAX_TOTAL or max(sizes, default=0) > MAX_FILE:
        raise ChangesError(
            f"session 的修改超過上限（{MAX_CHANGED} 個檔案、單檔 {MAX_FILE // 1024} KB、總計 {MAX_TOTAL // 1024 // 1024} MB）；"
            "若是建置產物，請加入執行環境的 exclude")
    return sorted(changes, key=lambda c: c.path), skipped


# -- what the user sees ----------------------------------------------------------------------------
def _lines(data: bytes | None) -> list[str] | None:
    if data is None:
        return []
    if b"\0" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = text.split("\n")
    return [*(line + "\n" for line in lines[:-1]), *([lines[-1]] if lines[-1] else [])]


def _shown(line: str) -> str:
    """Characters that would hide or reorder what the line says are named instead."""

    return "".join(c if c == "\t" or visible(c) else f"<U+{ord(c):04X}>" for c in line)


def show(change: Change, limit: int | None = DIFF_LINES) -> dict:
    """One file for the screens: ``lines`` of a unified diff without its header, ``None`` for a binary file."""

    seen = {"path": change.path, "kind": change.kind, "old_size": len(change.old or b""), "new_size": len(change.new or b""),
            "added": 0, "removed": 0, "lines": None, "cut": False}
    old, new = _lines(change.old), _lines(change.new)
    if old is None or new is None:
        return seen
    if len(old) * len(new) > MAX_COMPARED:
        found = [f"@@ -1,{len(old)} +1,{len(new)} @@\n", *("-" + x for x in old), *("+" + x for x in new)]
    else:
        found = list(difflib.unified_diff(old, new))[2:]
    lines = []
    for line in found:
        seen["added"] += line[0] == "+"
        seen["removed"] += line[0] == "-"
        lines.append(_shown(line.removesuffix("\n")))
        if not line.endswith("\n"):
            lines.append("\\ 檔案結尾沒有換行")
    return seen | {"lines": lines[:limit], "cut": limit is not None and len(lines) > limit}


# -- the project folder ----------------------------------------------------------------------------
def _step(what: str) -> None:
    """Before each change on the disk; the tests stop here."""


class _Folder:
    """A project folder, entered one name at a time without ever following a link."""

    def __init__(self, root: Path) -> None:
        self.fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        self.owner = os.fstat(self.fd)

    def __enter__(self) -> _Folder:
        return self

    def __exit__(self, *_: object) -> None:
        os.close(self.fd)

    @contextmanager
    def within(self, path: str, make: bool = False) -> Iterator[tuple[int, str]]:
        """The folder a path is in, and its name there."""

        *parents, name = path.split("/")
        fd = os.dup(self.fd)
        try:
            for part in parents:
                if make:
                    try:
                        os.stat(part, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        _step(f"mkdir {part}")
                        os.mkdir(part, 0o755, dir_fd=fd)
                        self._own(part, fd, (0o755, self.owner.st_uid, self.owner.st_gid))
                inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = inner
            yield fd, name
        finally:
            os.close(fd)

    @staticmethod
    def _own(name: str, fd: int, owned: tuple[int, int, int] | list[int]) -> None:
        mode, uid, gid = owned
        try:
            os.chown(name, uid, gid, dir_fd=fd, follow_symlinks=False)
        except OSError:  # not root, or a mount that has no owners
            pass
        os.chmod(name, mode, dir_fd=fd)

    def look(self, path: str) -> os.stat_result | None:
        """``None``: nothing there. ``OSError``: something on the way is no folder.

        The folder's list decides: where Docker Desktop mounts a folder of a Mac, a name in another case is
        still found by itself long after the file has gone."""

        try:
            with self.within(path) as (fd, name):
                found, names = os.stat(name, dir_fd=fd, follow_symlinks=False), os.listdir(fd)
        except FileNotFoundError:
            return None
        return found if name in names or _key(name) in map(_key, names) else None

    def holds(self, path: str, content: bytes | None) -> bool:
        """Whether the path is a plain file with this content (``None``: is not there)."""

        try:
            found = self.look(path)
        except OSError:
            return False
        if content is None or found is None:
            return content is None and found is None
        if not stat.S_ISREG(found.st_mode) or found.st_size != len(content):
            return False
        with self.within(path) as (fd, name):
            with open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd), "rb") as f:
                return f.read(len(content) + 1) == content

    def same_file(self, path: str, other: str) -> bool:
        found, that = self.look(path), self.look(other)
        return bool(found and that) and (found.st_dev, found.st_ino) == (that.st_dev, that.st_ino)

    def _under(self, path: str) -> Iterator[str]:
        """What is in a folder at any depth; an empty folder counts for nothing."""

        with self.within(path) as (fd, name):
            here = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            for entry in os.scandir(here):
                inner = f"{path}/{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    yield from self._under(inner)
                else:
                    yield inner
        finally:
            os.close(here)

    def conflicts(self, changes: list[Change]) -> list[str]:
        going = {c.path for c in changes if c.new is None}
        names = {_key(path): path for path in going}

        def as_seen(c: Change) -> bool:
            if self.holds(c.path, c.old):
                return True
            if c.old is not None:
                return False
            if going & set(_parents(c.path)):
                return True  # a file makes room for a folder
            try:
                if (other := names.get(_key(c.path))) and self.same_file(c.path, other):
                    return True  # only the case of its name changes, where that is one file
                found = self.look(c.path)
                return found is not None and stat.S_ISDIR(found.st_mode) and set(self._under(c.path)) <= going
            except OSError:
                return False

        return [c.path for c in changes if not as_seen(c)]

    def missing_folders(self, changes: list[Change]) -> list[str]:
        folders = {p for c in changes if c.new is not None for p in _parents(c.path)}

        def is_there(path: str) -> bool:
            try:
                found = self.look(path)
            except OSError:
                return False
            return found is not None and stat.S_ISDIR(found.st_mode)

        return sorted(p for p in folders if not is_there(p))

    def owners(self, changes: list[Change]) -> dict[str, list[int]]:
        found = {}
        for c in changes:
            if c.old is not None and (s := self.look(c.path)):
                found[c.path] = [s.st_mode & 0o777, s.st_uid, s.st_gid]
        return found

    def _stage(self, stage: str, name: str, content: bytes, owned: list[int] | None) -> None:
        _step(f"stage {name}")
        with self.within(f"{stage}/{name}", make=True) as (fd, _):
            with open(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600, dir_fd=fd), "wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            self._own(name, fd, owned or (0o644, self.owner.st_uid, self.owner.st_gid))

    def _move_aside(self, path: str, to: str) -> None:
        """Into our own folder, so nothing can be there yet. A plain rename: on a folder that Docker Desktop
        mounts, a name that was linked and then removed still seems to be there."""

        with self.within(path) as (source, name), self.within(to, make=True) as (target, last):
            _step(f"move {path} to {to}")
            os.rename(name, last, src_dir_fd=source, dst_dir_fd=target)
            os.fsync(target)

    def _move(self, path: str, to: str) -> None:
        """Only to a name that is free: what somebody just put there is never replaced."""

        with self.within(path) as (source, name), self.within(to, make=True) as (target, last):
            _step(f"move {path} to {to}")
            try:
                os.link(name, last, src_dir_fd=source, dst_dir_fd=target, follow_symlinks=False)
            except OSError:  # a file system without hard links, or a name that is only remembered (see ``look``)
                if _key(last) in map(_key, os.listdir(target)):
                    raise FileExistsError(errno.EEXIST, "exists", to) from None
                os.rename(name, last, src_dir_fd=source, dst_dir_fd=target)
            else:
                _step(f"unlink {path}")
                os.unlink(name, dir_fd=source)
            os.fsync(target)

    def _remove(self, path: str) -> None:
        with self.within(path) as (fd, name):
            _step(f"remove {path}")
            os.unlink(name, dir_fd=fd)
            os.fsync(fd)

    def _remove_folder(self, path: str) -> None:
        """Only empty ones."""

        with self.within(path) as (fd, name):
            here = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                inner = os.listdir(here)
            finally:
                os.close(here)
            for one in inner:
                self._remove_folder(f"{path}/{one}")
            _step(f"rmdir {path}")
            os.rmdir(name, dir_fd=fd)

    def clear(self, stage: str) -> None:
        if stage not in os.listdir(self.fd):
            return
        for path in list(self._under(stage)):
            self._remove(path)
        self._remove_folder(stage)

    def put(self, changes: list[Change], owners: dict[str, list[int]], stage: str) -> None:
        """Old files are moved aside and looked at there, so an edit made a moment ago is seen and never lost.

        The staging folder is the record of how far this got: before ``ready`` nothing is touched, ``old-i``
        is there once a file was moved aside, ``new-i`` until the new one was placed."""

        for i, c in enumerate(changes):
            if c.new is not None:
                self._stage(stage, f"new-{i}", c.new, owners.get(c.path))
        if conflicts := self.conflicts(changes):  # changed while the new files were prepared
            raise Conflict(conflicts)
        self._stage(stage, READY, b"", None)
        # What goes makes room first; then file by file, so that none is away for longer than a moment.
        for i, c in sorted(enumerate(changes), key=lambda x: x[1].new is not None):
            if c.old is not None:
                try:
                    self._move_aside(c.path, f"{stage}/old-{i}")
                except FileNotFoundError:
                    raise Conflict([c.path]) from None
                if not self.holds(f"{stage}/old-{i}", c.old):
                    raise Conflict([c.path])
            if c.new is not None:
                try:
                    if c.old is None and (found := self.look(c.path)) and stat.S_ISDIR(found.st_mode):
                        self._remove_folder(c.path)
                    self._move(f"{stage}/new-{i}", c.path)
                except (FileExistsError, NotADirectoryError):
                    raise Conflict([c.path]) from None
        # An editor that had the old file open may have saved into it since.
        late = [c.path for i, c in enumerate(changes) if c.old is not None and not self.holds(f"{stage}/old-{i}", c.old)]
        # Or somebody made a file again that has just gone.
        files = {_key(c.path) for c in changes if c.new is not None}
        folders = {_key(p) for c in changes if c.new is not None for p in _parents(c.path)}
        late += [c.path for c in changes if c.new is None and not self.holds(c.path, None)
                 and _key(c.path) not in folders and not files & {_key(p) for p in (c.path, *_parents(c.path))}]
        if late:
            raise Conflict(late)

    def remove_empty(self, folders: Iterable[str]) -> None:
        for path in sorted(folders, reverse=True):
            try:
                self._remove_folder(path)
            except OSError:  # not there, or somebody put a file in it
                pass

    def put_back(self, changes: list[Change], owners: dict[str, list[int]], stage: str, made: list[str],
                 beside: Callable[[str], None]) -> None:
        """Undo a :meth:`put` that got anywhere; cut off itself, it can be done again. What somebody else
        changed since stays. ``beside`` is told the name under which an old file will be kept that has lost its
        place. The staging folder is left to the caller, to go once this is on record."""

        def there() -> set[str]:
            try:
                with self.within(f"{stage}/x") as (fd, _):
                    return set(os.listdir(fd))
            except FileNotFoundError:
                return set()

        names = there()
        if READY in names:
            for i, c in enumerate(changes):
                ours = f"{stage}/new-{i}"
                if c.new is None or not self.holds(c.path, c.new):
                    continue
                if f"new-{i}" not in names:
                    self._move_aside(c.path, ours)
                elif self.same_file(ours, c.path):  # placed, but not yet gone from here
                    self._remove(c.path)
            self.remove_empty(made)
            # Looked at once more before anything is taken for somebody else's: a folder that Docker Desktop
            # mounts says now and then that something is not there although it is.
            left = there()
            for i, c in enumerate(changes):
                if c.new is not None and f"new-{i}" not in left and self.holds(c.path, c.new):
                    raise OSError(errno.EAGAIN, "not put back", c.path)
            for i, c in enumerate(changes):
                if f"old-{i}" not in names:
                    continue
                old = f"{stage}/old-{i}"
                try:
                    if (found := self.look(c.path)) and stat.S_ISDIR(found.st_mode) and not any(self._under(c.path)):
                        self._remove_folder(c.path)  # an empty folder is nobody's work
                except NotADirectoryError:  # a file where one of its folders was
                    pass
                if self.holds(c.path, None):
                    self._move(old, c.path)  # as it is now: with an edit that was saved into it
                elif taken := self._taken(c.path, old, c.old):
                    # One name per write, so that a second try finds what the first one did.
                    name = f"{taken}.ala-old-{stage[-6:]}{c.path[len(taken):]}"
                    beside(name)
                    if self.holds(name, None):
                        self._move(old, name)
            names = there()  # and once more before the old files here go
            for i, c in enumerate(changes):
                if f"old-{i}" in names and self.holds(c.path, None):
                    raise OSError(errno.EAGAIN, "not put back", c.path)
        elif any(name.startswith("old-") for name in names):
            raise OSError(errno.EAGAIN, "not all of the folder is seen", stage)

    def _taken(self, path: str, aside: str, old: bytes | None) -> str | None:
        """What keeps the file ``aside`` from its place: a folder of its name, or a file where one of its folders
        was. A file somebody saved under its name is the newer one, so that ``aside`` may go, unless it has an
        edit of its own."""

        for parent in _parents(path):
            found = self.look(parent)
            if found is not None and not stat.S_ISDIR(found.st_mode):
                return parent
        found = self.look(path)
        if found is None:
            raise OSError(errno.EAGAIN, "neither there nor free", path)
        if stat.S_ISDIR(found.st_mode) or not (self.holds(aside, old) or self.same_file(aside, path)):
            return path
        return None


# -- what is kept ----------------------------------------------------------------------------------
def _pack(files: dict[str, bytes]) -> bytes:
    return build_tar(files)


def _unpack(path: Path) -> dict[str, bytes]:
    with tarfile.open(path) as t:
        return {m.name: t.extractfile(m).read() for m in t if m.isfile()}


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    with open(new, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class ChangeStore:
    """All methods block; run them in a thread."""

    def __init__(self, root: Path) -> None:
        self._root = root
        # One at a time per project: writes, and the copies sessions start from.
        self.locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self.at_work: set[str] = set()  # sessions a line still works on, whatever the database says

    def _dir(self, project_id: str, session_id: str) -> Path:
        return self._root / project_id / session_id

    # -- the start
    def save_base(self, project_id: str, session_id: str, files: dict[str, bytes]) -> None:
        _save(self._dir(project_id, session_id) / "base.tar", _pack(files))

    def base(self, project_id: str, session_id: str) -> dict[str, bytes] | None:
        path = self._dir(project_id, session_id) / "base.tar"
        return _unpack(path) if path.exists() else None

    # -- the proposal
    def propose(self, project_id: str, session_id: str, changes: list[Change], skipped: dict[str, str]) -> dict:
        """Keep the changes in place of earlier ones. Returns the summary for the database."""

        files = {f"{side}/{c.path}": data for c in changes for side, data in (("old", c.old), ("new", c.new)) if data is not None}
        files["skipped.json"] = json.dumps(skipped, ensure_ascii=False).encode()
        packed = _pack(files)
        _save(self._dir(project_id, session_id) / "proposal.tar", packed)
        self._write_state(project_id, session_id, {"state": "proposed"})
        shown = [show(c, 0) for c in changes]
        return {"state": "proposed", "revision": hashlib.sha256(packed).hexdigest()[:16], "skipped": skipped,
                "files": [{k: s[k] for k in ("path", "kind", "added", "removed")} | {"binary": s["lines"] is None} for s in shown]}

    def proposal(self, project_id: str, session_id: str) -> tuple[list[Change], dict[str, str]] | None:
        """``None``: there is none, or it is no longer kept."""

        path = self._dir(project_id, session_id) / "proposal.tar"
        if not path.exists():
            return None
        files = _unpack(path)
        skipped = json.loads(files.pop("skipped.json"))
        paths = sorted({name.split("/", 1)[1] for name in files})
        return [Change(p, files.get(f"old/{p}"), files.get(f"new/{p}")) for p in paths], skipped

    def state(self, project_id: str, session_id: str) -> str | None:
        return self._read_state(project_id, session_id).get("state")

    def beside(self, project_id: str, session_id: str, project: Path) -> list[str]:
        """The old files of this session that lie next to their place, as long as the user has left them there."""

        names = self._beside(project_id, session_id)
        if not names:
            return []
        with _Folder(project) as folder:
            return [name for name in names if not folder.holds(name, None)]

    def _beside(self, project_id: str, session_id: str) -> list[str]:
        try:
            return json.loads((self._dir(project_id, session_id) / "beside.json").read_bytes())
        except FileNotFoundError:
            return []

    # -- what was run
    def commands(self, project_id: str, session_id: str) -> dict[str, list[dict]]:
        """By agent: ``turn`` and ``command`` of each, oldest first."""

        try:
            return json.loads((self._dir(project_id, session_id) / "commands.json").read_bytes())
        except FileNotFoundError:
            return {}

    def save_commands(self, project_id: str, session_id: str, turn: int, ran: dict[str, list[str]]) -> None:
        """All that ``ran`` in this turn so far, in place of what is kept of the turn: it may be read twice."""

        kept = self.commands(project_id, session_id)
        for agent, commands in ran.items():
            before = [c for c in kept.get(agent, []) if c["turn"] != turn]
            kept[agent] = [*before, *({"turn": turn, "command": c} for c in commands)][-COMMANDS:]
        _save(self._dir(project_id, session_id) / "commands.json", json.dumps(kept, ensure_ascii=False).encode())

    def _read_state(self, project_id: str, session_id: str) -> dict:
        try:
            return json.loads((self._dir(project_id, session_id) / "state.json").read_bytes())
        except FileNotFoundError:
            return {}

    def _write_state(self, project_id: str, session_id: str, state: dict) -> None:
        _step(f"state {state['state']}{' doing' if state.get('doing') else ''}")
        _save(self._dir(project_id, session_id) / "state.json", json.dumps(state, ensure_ascii=False).encode())

    # -- into the project and back
    def apply(self, project_id: str, session_id: str, project: Path) -> None:
        """Raises :class:`Conflict` or :class:`ChangesError`; then the project is as it was. Twice is fine."""

        self._switch(project_id, session_id, project, "proposed", "applied")

    def undo(self, project_id: str, session_id: str, project: Path) -> None:
        self._switch(project_id, session_id, project, "applied", "undone")

    def retract(self, project_id: str, session_id: str, project: Path) -> None:
        """Take back an :meth:`apply` whose approval could not be carried through: it is asked for again."""

        self._switch(project_id, session_id, project, "applied", "proposed", ask=True)

    def _switch(self, project_id: str, session_id: str, project: Path, since: str, to: str, **more: object) -> None:
        with self.locks[project_id]:
            state, kept = self._read_state(project_id, session_id), self.proposal(project_id, session_id)
            if kept is None or state.get("state") not in (since, to):
                raise ChangesError("找不到這張任務的修改內容，可能已超過保留的數量")
            if state["state"] == to:
                return
            changes = kept[0] if to == "applied" else [c.reversed() for c in kept[0]]
            try:
                if state.get("doing"):
                    self._put_back(project_id, session_id, project)
                    state = self._read_state(project_id, session_id)
                if not changes:
                    self._write_state(project_id, session_id, {"state": to, **more})
                    return
                with _Folder(project) as folder:
                    self._clear_stages(project_id, folder)
                    if conflicts := folder.conflicts(changes):
                        raise Conflict(conflicts)
                    owners = state.get("owners", {}) | folder.owners(changes)
                    doing = {"to": to, "stage": STAGE + secrets.token_hex(8), "made": folder.missing_folders(changes)}
                    # Folders made for the changes go again with them.
                    before = {"state": since, "owners": owners, "made": state.get("made", [])}
                    # ``stage`` is named again once all is written: from then on it is only rubbish.
                    self._write_state(project_id, session_id, {**before, "doing": doing})
                    try:
                        folder.put(changes, owners, doing["stage"])
                        after = {"state": to, "owners": owners, "made": doing["made"] if to == "applied" else [],
                                 "stage": doing["stage"], **more}
                        self._write_state(project_id, session_id, after)
                    except Exception as e:
                        self._put_back(project_id, session_id, project)
                        if beside := self.beside(project_id, session_id, project):
                            note = f"。原位置被占用的舊檔案另存為：{'、'.join(beside)}"
                            if isinstance(e, Conflict):
                                raise Conflict(e.paths, note) from e
                            raise ChangesError(f"無法寫入專案，已還原{note}") from e
                        raise
                    try:  # done; the rest is only tidying
                        folder.clear(doing["stage"])
                        if to != "applied":
                            folder.remove_empty(before["made"])
                    except OSError:
                        logger.exception("session %s: %s could not be removed", session_id, doing["stage"])
            except _Stuck as e:
                raise ChangesError("寫入中斷，專案還沒有完全還原。排除問題（例如磁碟空間）後再按一次，或重新啟動後端") from e
            except OSError as e:
                logger.exception("session %s: its changes could not be written", session_id)
                raise ChangesError(f"無法寫入專案（{errno.errorcode.get(e.errno or 0, type(e).__name__)}），專案維持原狀") from e

    def _put_back(self, project_id: str, session_id: str, project: Path) -> dict:
        """Undo the write that ``doing`` names. Returns the state after it; :class:`_Stuck` if that fails too."""

        try:
            state = self._read_state(project_id, session_id)
            doing = state.pop("doing")
            changes = self.proposal(project_id, session_id)[0]
            if doing["to"] != "applied":
                changes = [c.reversed() for c in changes]

            def beside(name: str) -> None:  # on record before the file is there, so no crash can lose the name
                logger.warning("session %s: an old file whose place is taken is kept as %s", session_id, name)
                names = self._beside(project_id, session_id)
                if name in names:
                    return
                names.append(name)
                _save(self._dir(project_id, session_id) / "beside.json", json.dumps(names, ensure_ascii=False).encode())

            for left in reversed(range(PUT_BACK_TRIES)):
                try:
                    with _Folder(project) as folder:
                        folder.put_back(changes, state["owners"], doing["stage"], doing["made"], beside)
                    break
                except OSError:
                    if not left:
                        raise
                    time.sleep(0.3)
            state["stage"] = doing["stage"]
            self._write_state(project_id, session_id, state)
            try:  # put back and on record: the rest is only tidying
                with _Folder(project) as folder:
                    folder.clear(doing["stage"])
            except OSError:
                logger.exception("session %s: %s could not be removed", session_id, doing["stage"])
            return state
        except Exception as e:
            logger.exception("session %s: the write that was cut off could not be undone", session_id)
            raise _Stuck from e

    def recover(self, project_id: str, project: Path) -> list[str]:
        """After a crash: put the project back where a write was cut off. Returns the sessions whose approval
        has to be asked for again."""

        found = []
        with self.locks[project_id]:
            for path in sorted((self._root / project_id).glob("*/state.json")):
                id = path.parent.name
                try:
                    state = self._read_state(project_id, id)
                    if state.get("doing"):
                        state = self._put_back(project_id, id, project)
                        logger.warning("session %s: a write that was cut off is undone", id)
                        found.append(id)
                    elif state.get("ask"):
                        found.append(id)
                except (_Stuck, OSError, ValueError):  # one session's trouble must not keep the backend from starting
                    logger.error("session %s: its files are not looked after", id)
            try:
                with _Folder(project) as folder:
                    self._clear_stages(project_id, folder)
            except (OSError, ValueError):
                logger.exception("project %s: old staging folders are not removed", project_id)
        return found

    def _clear_stages(self, project_id: str, folder: _Folder) -> None:
        """Folders of writes that were finished, when the backend ended before it had removed them."""

        names = set(os.listdir(folder.fd))
        for path in (self._root / project_id).glob("*/state.json"):
            state = self._read_state(project_id, path.parent.name)
            if not state.get("doing") and state.get("stage") in names:
                folder.clear(state["stage"])

    # -- the end
    def tidy(self, project_id: str, open_sessions: Iterable[str]) -> None:
        """Sessions that are over need no base, and only the last ones keep their changes. The names of old files
        kept beside their place stay, and so do the commands."""

        kept: dict[bool, int] = defaultdict(int)
        busy = {*open_sessions, *self.at_work}
        folders = [p for p in (self._root / project_id).glob("*") if p.is_dir() and p.name not in busy]
        for path in sorted(folders, key=lambda p: p.stat().st_mtime, reverse=True):
            state = self._read_state(project_id, path.name)
            if state.get("doing"):
                continue
            (path / "base.tar").unlink(missing_ok=True)
            applied = state.get("state") == "applied"
            kept[applied] += 1
            if state and kept[applied] <= KEEP:
                continue
            if not any((path / name).exists() for name in STAYS):
                shutil.rmtree(path, ignore_errors=True)
                continue
            for other in path.iterdir():  # the user can still find the old files by their names
                if other.name not in (*STAYS, "state.json"):
                    shutil.rmtree(other) if other.is_dir() else other.unlink()
