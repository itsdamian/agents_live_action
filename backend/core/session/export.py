"""What a session leaves in its project copy, read as hostile input (plan S8, S9)."""

from __future__ import annotations

import re
import tarfile
from dataclasses import dataclass, field
from typing import BinaryIO

from core.execution.workspace import MAX_PROJECT_BYTES, ROOT_EXCLUDED_DIRS, WorkspaceError, _excluded

# The platform's own files: with them a session could give itself tasks or change how it is tested.
SYSTEM_FILES = frozenset({"tasks.yaml", "todo.md", "execution.yaml"})
STAGE = ".ala-write-"  # the folder new files are prepared in while they are written back
MAX_FILES = 20_000
MAX_SKIPPED = 100
MAX_PATH = 400


@dataclass
class Export:
    files: dict[str, bytes] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # path (a folder once) -> why; for the user, cut
    links: set[str] = field(default_factory=set)  # what is there but no plain file

    def skip(self, path: str, why: str) -> None:
        if len(self.skipped) < MAX_SKIPPED:
            self.skipped.setdefault("".join(c if visible(c) else "?" for c in path)[:MAX_PATH], why)


# Printable for Python, but nothing to see: fillers, the blank Braille cell, variation selectors.
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def visible(c: str) -> bool:
    return c.isprintable() and not _BLANK.match(c)


def _refused(path: str, exclude: list[str]) -> tuple[str, str] | None:
    """The path (or the folder it is in) that may not come back, and why. Upper and lower case are the
    same here: on macOS and Windows ``.GIT/config`` is git's own file."""

    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts) or "\\" in path or not all(map(visible, path)) or len(path) > MAX_PATH:
        return path, "檔名不合法"
    # Whatever they are: a folder named TODO.md is as bad as another TODO.md.
    if (first := parts[0].casefold()) in SYSTEM_FILES | ROOT_EXCLUDED_DIRS or first.startswith(STAGE):
        return parts[0], "系統自己的檔案"
    # ``.git`` may also be a file that names a repository elsewhere; Windows ignores a dot or space at the end.
    for i, part in enumerate(parts, 1):
        if part[-1] in ". ":
            return path, "檔名不合法"
        if re.fullmatch(r"(?i)\.git|git~\d|\.env(\..*)?", part):
            return "/".join(parts[:i]), "不帶回的項目"
    for i in range(1, len(parts) + 1):
        prefix, is_dir = "/".join(parts[:i]), i < len(parts)
        if _excluded(prefix, is_dir, exclude) or _excluded(prefix.casefold(), is_dir, []):
            return prefix, "不帶回的項目"
    return None


def read_export(tar: BinaryIO, exclude: list[str] | None = None) -> Export:
    """The files under ``src/``. Raises :class:`WorkspaceError` when it is no usable copy."""

    found, total = Export(), 0
    try:
        with tarfile.open(fileobj=tar, mode="r|") as entries:
            for entry in entries:
                if entry.name == "src" and entry.isdir():
                    continue
                if not entry.name.startswith("src/"):
                    raise WorkspaceError("session 交回的檔案格式不正確")
                path = entry.name.removeprefix("src/")
                if refused := _refused(path + ("/x" if entry.isdir() else ""), exclude or []):
                    if not entry.isdir() or refused[0] != path + "/x":
                        found.skip(*refused)
                    continue
                if entry.isdir():
                    continue
                if not entry.isreg():
                    found.skip(path, "連結或特殊檔案")
                    found.links.add(path)
                    if len(found.links) > MAX_FILES:
                        raise WorkspaceError(f"session 完成後的專案有超過 {MAX_FILES} 個連結")
                    continue
                total += entry.size
                if total > MAX_PROJECT_BYTES or len(found.files) >= MAX_FILES:
                    raise WorkspaceError(
                        f"session 完成後的專案超過 {MAX_PROJECT_BYTES // (1024 * 1024)} MB 或 {MAX_FILES} 個檔案；"
                        "若是建置產物，請加入執行環境的 exclude")
                found.files[path] = entries.extractfile(entry).read()
    except (tarfile.TarError, EOFError, UnicodeError) as e:
        raise WorkspaceError("session 交回的檔案無法讀取") from e
    return found
