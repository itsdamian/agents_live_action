"""Build the in-memory workspace tar for a run (execution-station plan E4, spec R3).

Copies ``projects/<p>/`` (minus excluded paths and symlinks), overlays the files from the make
stations' manifest and returns a tar. Nothing is written to the project folder.
"""

from __future__ import annotations

import fnmatch
import io
import os
import tarfile
from pathlib import Path

SANDBOX_UID = 65534
MAX_PROJECT_BYTES = 20 * 1024 * 1024

# Excluded at the project root only (they hold the platform's own files).
ROOT_EXCLUDED_DIRS = frozenset({"agents", "deliverables", "logs"})
# Excluded at any depth.
EXCLUDED_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__"})


class WorkspaceError(Exception):
    """The workspace cannot be built; the message is shown in the run report."""


def _excluded(rel: str, is_dir: bool, exclude: list[str]) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    if len(parts) == 1 and is_dir and name in ROOT_EXCLUDED_DIRS:
        return True
    if is_dir and name in EXCLUDED_DIR_NAMES:
        return True
    if not is_dir and name.startswith(".env"):
        return True
    for pat in exclude:
        p = pat.strip().rstrip("/")
        if fnmatch.fnmatchcase(rel, p) or fnmatch.fnmatchcase(name, p):
            return True
    return False


def collect_project_files(project_path: str | Path, exclude: list[str] | None = None) -> dict[str, bytes]:
    """Relative posix path -> content for the project's copyable files."""

    root = Path(project_path)
    exclude = exclude or []
    files: dict[str, bytes] = {}
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        keep = []
        for d in sorted(dirnames):
            rel = f"{rel_dir}/{d}" if rel_dir else d
            if os.path.islink(os.path.join(dirpath, d)) or _excluded(rel, True, exclude):
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            rel = f"{rel_dir}/{f}" if rel_dir else f
            full = os.path.join(dirpath, f)
            if os.path.islink(full) or not os.path.isfile(full) or _excluded(rel, False, exclude):
                continue
            total += os.path.getsize(full)
            if total > MAX_PROJECT_BYTES:
                raise WorkspaceError(
                    f"專案檔案超過 {MAX_PROJECT_BYTES // (1024 * 1024)} MB，無法放進沙盒；請用 exclude 排除大型檔案"
                )
            files[rel] = Path(full).read_bytes()
    return files


def _overlay(files: dict[str, bytes], path: str, data: bytes) -> None:
    """Put ``path`` into ``files``; a file replaces a directory (and vice versa) at that path."""

    parts = path.split("/")
    for i in range(1, len(parts)):
        files.pop("/".join(parts[:i]), None)  # a file where the new path needs a directory
    prefix = path + "/"
    for k in [k for k in files if k.startswith(prefix)]:
        del files[k]  # a directory where the new path is a file
    files[path] = data


def build_tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    dirs: set[str] = set()
    for path in files:
        parts = path.split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for d in sorted(dirs):
            ti = tarfile.TarInfo(d)
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            ti.uid = ti.gid = SANDBOX_UID
            tf.addfile(ti)
        for path in sorted(files):
            data = files[path]
            ti = tarfile.TarInfo(path)
            ti.size = len(data)
            ti.mode = 0o644
            ti.uid = ti.gid = SANDBOX_UID
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def build_workspace(
    project_path: str | Path,
    manifest_files: dict[str, str] | None = None,
    exclude: list[str] | None = None,
) -> bytes:
    """Project copy + manifest overlay as tar bytes (owner 65534, 0644/0755)."""

    files = collect_project_files(project_path, exclude)
    for path, content in (manifest_files or {}).items():
        _overlay(files, path, content.encode())
    return build_tar(files)
