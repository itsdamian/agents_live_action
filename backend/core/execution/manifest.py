"""Parse a make station's file manifest (execution-station plan E3, spec R2/R5).

A manifest is ordinary Markdown: fenced blocks whose info string carries ``path=<relative path>``
become workspace files, and a ``run-commands`` block holds a JSON array of argv arrays the author
suggests running. Everything is validated here; nothing touches the disk.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_FILES = 200
MAX_SUGGESTED_ARGV = 32

RESERVED_TOP_DIRS = ("agents", "deliverables", "logs")

_OPEN_RE = re.compile(r"^```([^\s`]*)\s*(.*?)\s*$")
_PATH_ATTR_RE = re.compile(r"""(?:^|\s)path=(?:"([^"]*)"|'([^']*)'|(\S+))""")


@dataclass
class RejectedFile:
    path: str
    reason: str


@dataclass
class SuggestedCommand:
    argv: list[str]
    run: bool
    skip_reason: str | None = None


@dataclass
class Manifest:
    files: dict[str, str] = field(default_factory=dict)
    rejected: list[RejectedFile] = field(default_factory=list)
    commands: list[SuggestedCommand] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """No usable file: the run station must fail so the author can fix the format."""
        return not self.files

    @property
    def runnable_commands(self) -> list[list[str]]:
        return [c.argv for c in self.commands if c.run]


def check_path(raw: str) -> tuple[str | None, str | None]:
    """Return ``(normalised_path, None)`` or ``(None, reason)``."""

    if not raw or not raw.strip():
        return None, "路徑是空的"
    if "\x00" in raw:
        return None, "路徑含有空字元"
    if "\\" in raw:
        return None, "路徑含有反斜線"
    if raw.startswith("/"):
        return None, "不允許絕對路徑"
    if re.match(r"^[A-Za-z]:", raw):
        return None, "不允許絕對路徑"
    if raw.endswith("/"):
        return None, "路徑指向目錄而不是檔案"
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts:
        return None, "路徑是空的"
    if ".." in parts:
        return None, "路徑含有 .."
    if ".git" in parts:
        return None, "不允許 .git"
    if any(p.startswith(".env") for p in parts):
        return None, "不允許 .env 檔案"
    if parts[0] in RESERVED_TOP_DIRS:
        return None, f"不允許寫入 {parts[0]}/"
    return str(PurePosixPath(*parts)), None


def _scan_blocks(text: str) -> list[tuple[str, str, str]]:
    """Fenced blocks as ``(language, attrs, body)``. An unclosed block is ignored."""

    blocks: list[tuple[str, str, str]] = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = _OPEN_RE.match(lines[i])
        if not m:
            i += 1
            continue
        lang, attrs = m.group(1), m.group(2)
        j = i + 1
        body: list[str] = []
        while j < len(lines) and lines[j].strip() != "```":
            body.append(lines[j])
            j += 1
        if j >= len(lines):  # never closed
            break
        blocks.append((lang, attrs, "\n".join(body) + "\n" if body else ""))
        i = j + 1
    return blocks


def _parse_commands(body: str, manifest: Manifest) -> list[list[str]]:
    try:
        data = json.loads(body)
    except ValueError:
        manifest.notes.append("run-commands 區塊不是合法的 JSON，已忽略")
        return []
    if not isinstance(data, list):
        manifest.notes.append("run-commands 必須是 argv 陣列的陣列，已忽略")
        return []
    out: list[list[str]] = []
    for item in data:
        if (
            isinstance(item, list)
            and 1 <= len(item) <= MAX_SUGGESTED_ARGV
            and all(isinstance(a, str) and a.strip() for a in item)
        ):
            out.append(item)
        else:
            manifest.notes.append(f"run-commands 的項目格式不正確，已略過：{item!r}")
    return out


def parse_manifest(
    outputs: list[str], allow: list[str] | None = None, max_suggested: int = 3
) -> Manifest:
    """Overlay the manifests of several make outputs (seat order; later wins)."""

    allow = allow or []
    m = Manifest()
    seen_cmds: set[tuple[str, ...]] = set()
    suggested = 0
    for text in outputs:
        for lang, attrs, body in _scan_blocks(text or ""):
            if lang == "run-commands":
                for argv in _parse_commands(body, m):
                    key = tuple(argv)
                    if key in seen_cmds:
                        continue
                    seen_cmds.add(key)
                    if argv[0] not in allow:
                        m.commands.append(SuggestedCommand(argv, False, "未執行：不在允許清單"))
                    elif suggested >= max_suggested:
                        m.commands.append(SuggestedCommand(argv, False, f"未執行：超過建議指令上限 {max_suggested}"))
                    else:
                        suggested += 1
                        m.commands.append(SuggestedCommand(argv, True))
                continue
            pm = _PATH_ATTR_RE.search(attrs)
            if not pm:
                continue  # plain code block: a deliverable, not a workspace file
            raw = next(g for g in pm.groups() if g is not None)
            path, reason = check_path(raw)
            if path is None:
                m.rejected.append(RejectedFile(raw, reason or "路徑不合法"))
                continue
            size = len(body.encode())
            if size > MAX_FILE_BYTES:
                m.rejected.append(RejectedFile(path, f"單一檔案超過 {MAX_FILE_BYTES // 1024} KB"))
                continue
            old = len(m.files[path].encode()) if path in m.files else None
            total = sum(len(v.encode()) for v in m.files.values()) - (old or 0) + size
            if old is None and len(m.files) >= MAX_FILES:
                m.rejected.append(RejectedFile(path, f"檔案數超過 {MAX_FILES} 個"))
                continue
            if total > MAX_TOTAL_BYTES:
                m.rejected.append(RejectedFile(path, f"總大小超過 {MAX_TOTAL_BYTES // (1024 * 1024)} MB"))
                continue
            m.files[path] = body
    return m
