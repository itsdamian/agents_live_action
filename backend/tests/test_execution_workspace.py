"""Workspace tar building (execution-station Task 11)."""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
from pathlib import Path

import pytest

from core.execution import workspace as ws
from core.execution.workspace import WorkspaceError, build_workspace


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for dp, dn, fn in os.walk(root):
        dn.sort()
        for f in sorted(fn):
            p = Path(dp) / f
            h.update(str(p.relative_to(root)).encode())
            h.update(b"L" if p.is_symlink() else (p.read_bytes() if p.exists() else b"?"))
    return h.hexdigest()


def members(data: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        return {m.name: m for m in tf.getmembers()}


def content(data: bytes, name: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        return tf.extractfile(name).read()


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "proj"
    for rel, body in {
        "go.mod": "module x\n",
        "main.go": "package main\n",
        "pkg/a.go": "package pkg\n",
        ".git/config": "secret",
        ".env": "KEY=1",
        ".env.local": "KEY=2",
        "pkg/.env.prod": "K=3",
        "deliverables/T1/1_swe.md": "d",
        "logs/t.log": "l",
        "agents/swe.yaml": "a",
        "node_modules/x/i.js": "n",
        "pkg/__pycache__/c.pyc": "c",
        "sub/node_modules/y.js": "n",
        "tasks.yaml": "t",
    }.items():
        f = p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    return p


def test_excluded_paths_not_in_tar(proj):
    names = set(members(build_workspace(proj)))
    assert {"go.mod", "main.go", "pkg/a.go", "tasks.yaml", "pkg"} <= names
    for bad in (".git", ".env", ".env.local", "pkg/.env.prod", "deliverables", "logs", "agents",
                "node_modules", "pkg/__pycache__", "sub/node_modules"):
        assert not any(n == bad or n.startswith(bad + "/") for n in names), bad


def test_root_only_dirs_excluded_only_at_root(proj):
    (proj / "pkg" / "logs").mkdir()
    (proj / "pkg" / "logs" / "x.go").write_text("package l\n")
    assert "pkg/logs/x.go" in members(build_workspace(proj))


def test_custom_exclude(proj):
    names = set(members(build_workspace(proj, exclude=["tasks.yaml", "pkg/"])))
    assert "tasks.yaml" not in names and "pkg/a.go" not in names and "main.go" in names


def test_exclude_glob(proj):
    (proj / "big.dat").write_text("x")
    assert "big.dat" not in members(build_workspace(proj, exclude=["*.dat"]))


def test_manifest_overlays_and_overrides(proj):
    data = build_workspace(proj, {"main.go": "package new\n", "core/n.go": "package core\n"})
    assert content(data, "main.go") == b"package new\n"
    assert content(data, "core/n.go") == b"package core\n"
    assert content(data, "pkg/a.go") == b"package pkg\n"


def test_manifest_file_over_directory_and_back(proj):
    data = build_workspace(proj, {"pkg": "now a file\n"})
    m = members(data)
    assert m["pkg"].isfile() and "pkg/a.go" not in m
    data = build_workspace(proj, {"main.go/inner.go": "x\n"})
    m = members(data)
    assert m["main.go"].isdir() and "main.go/inner.go" in m


def test_symlinks_skipped(proj, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.symlink(outside, proj / "link.txt")
    os.symlink(tmp_path, proj / "linkdir")
    names = set(members(build_workspace(proj)))
    assert "link.txt" not in names and not any(n.startswith("linkdir") for n in names)


def test_ownership_and_modes(proj):
    m = members(build_workspace(proj, {"core/n.go": "x\n"}))
    for name, info in m.items():
        assert info.uid == info.gid == 65534
        assert info.mode == (0o755 if info.isdir() else 0o644), name
    assert m["core"].isdir()


def test_project_not_modified(proj):
    before = tree_hash(proj)
    build_workspace(proj, {"main.go": "changed\n", "new/x.go": "n\n"})
    assert tree_hash(proj) == before
    assert not (proj / "new").exists()


def test_size_cap(proj, monkeypatch):
    monkeypatch.setattr(ws, "MAX_PROJECT_BYTES", 100)
    (proj / "big.bin").write_bytes(b"a" * 200)
    with pytest.raises(WorkspaceError, match="MB"):
        build_workspace(proj)


def test_excluded_files_do_not_count_toward_cap(proj, monkeypatch):
    (proj / "node_modules" / "huge").write_bytes(b"a" * 10_000)
    monkeypatch.setattr(ws, "MAX_PROJECT_BYTES", 1000)
    build_workspace(proj)


def test_deterministic(proj):
    assert build_workspace(proj, {"a.go": "x\n"}) == build_workspace(proj, {"a.go": "x\n"})


def test_tar_accepted_by_runner_repack(proj):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runner"))
    from sandbox import repack_tar

    out = repack_tar(build_workspace(proj, {"core/n.go": "x\n"}))
    assert b"core/n.go" in out
