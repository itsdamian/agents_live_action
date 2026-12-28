"""Bring somebody else's code into ``projects/<id>/source`` (live-action-hud plan section 8).

Two sources: a folder under ``IMPORT_ROOT`` (copied, never referenced) and a public GitHub repository
(its tarball; no git, so no hooks and no submodules). Everything that comes in is untrusted data: only
regular files are written, symlinks and special files are left out, and hard limits apply to the
number of files, their size and, for GitHub, the download itself.

This module holds the parts without state. The import job around them (one at a time, the database
row, the move into ``projects/``) lives in the import service.
"""

from __future__ import annotations

import asyncio
import errno
import gzip
import os
import re
import shutil
import stat
import tarfile
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urljoin, urlsplit

import httpx


class ImportSourceError(ValueError):
    """The source is not acceptable or can not be read. The message is shown to the user."""


class ImportLimitError(ImportSourceError):
    """The source is larger than an import may be."""


# ---------------------------------------------------------------------------
# What is left out, and the limits
# ---------------------------------------------------------------------------

# Compared in lower case: the host's file system may not tell ``.ENV`` from ``.env``.
_EXCLUDED_NAMES = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target",
    ".idea", ".vscode", ".ds_store",
    # caches
    ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".gradle",
    ".parcel-cache", ".turbo", ".npm", ".yarn",
})


def is_excluded(name: str) -> bool:
    """Whether a file or folder of this name is never imported (dependencies, caches, ``.env*``)."""

    lowered = name.lower()
    return lowered in _EXCLUDED_NAMES or lowered.startswith(".env")


@dataclass(frozen=True)
class ImportLimits:
    total_bytes: int = 50 * 1024 * 1024
    files: int = 5000
    file_bytes: int = 2 * 1024 * 1024  # a larger file is left out, the import goes on
    # GitHub only
    archive_bytes: int = 30 * 1024 * 1024
    unpacked_bytes: int = 500 * 1024 * 1024  # everything read from the archive, left-out files too
    seconds: float = 60.0


DEFAULT_LIMITS = ImportLimits()


@dataclass
class ImportStats:
    files: int = 0
    bytes: int = 0
    skipped: Counter[str] = field(default_factory=Counter)  # excluded, link, special, large, unsafe, unreadable
    sha: str | None = None

    def as_dict(self) -> dict:
        data: dict = {"files": self.files, "bytes": self.bytes, "skipped": dict(self.skipped)}
        if self.sha is not None:
            data["sha"] = self.sha
        return data


class _TreeWriter:
    """Writes regular files below a new folder and enforces the limits. The folder goes on any error."""

    def __init__(self, dest: Path, limits: ImportLimits) -> None:
        self.dest = dest
        self.limits = limits
        self.stats = ImportStats()

    def __enter__(self) -> _TreeWriter:
        self.dest.mkdir(parents=True)  # must be new: what is removed on an error is only ours
        self._root = self.dest.resolve()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            shutil.rmtree(self.dest, ignore_errors=True)

    def skip(self, reason: str) -> None:
        self.stats.skipped[reason] += 1

    def add(self, parts: tuple[str, ...], source: BinaryIO) -> None:
        """Copy one file; ``parts`` is its path below the folder, already free of ``..``."""

        data = source.read(self.limits.file_bytes + 1)
        if len(data) > self.limits.file_bytes:
            self.skip("large")
            return
        if self.stats.files + 1 > self.limits.files:
            raise ImportLimitError(f"檔案太多，上限是 {self.limits.files} 個。")
        if self.stats.bytes + len(data) > self.limits.total_bytes:
            raise ImportLimitError(f"內容太大，上限是 {self.limits.total_bytes // (1024 * 1024)} MB。")
        target = self.dest.joinpath(*parts)
        try:
            if not target.resolve().is_relative_to(self._root):
                self.skip("unsafe")
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except (FileExistsError, NotADirectoryError):  # the same name twice, or a file used as a folder
            self.skip("unsafe")
            return
        except OSError as exc:
            if exc.errno not in (errno.ENAMETOOLONG, errno.EILSEQ, errno.EINVAL):
                raise
            self.skip("unsafe")
            return
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        self.stats.files += 1
        self.stats.bytes += len(data)


# ---------------------------------------------------------------------------
# A local folder
# ---------------------------------------------------------------------------


def resolve_local_source(root: Path, relative: str) -> Path:
    """The folder ``relative`` names below ``root`` (``IMPORT_ROOT``), or ``ImportSourceError``."""

    if not relative or "\0" in relative:
        raise ImportSourceError("請選一個資料夾。")
    if relative.startswith("/"):
        raise ImportSourceError("只能用匯入根目錄底下的相對路徑。")
    parts = [p for p in relative.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ImportSourceError("路徑不能含有 . 或 ..。")
    if any(is_excluded(p) for p in parts):
        raise ImportSourceError("這個資料夾不在可匯入的範圍。")
    base = root.resolve()
    try:
        path = base.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError):  # missing, too long, or a loop of symlinks
        raise ImportSourceError("找不到這個資料夾。") from None
    if path == base or not path.is_relative_to(base):
        raise ImportSourceError("這個資料夾不在匯入根目錄裡。")
    if any(is_excluded(p) for p in path.relative_to(base).parts):  # a symlink to something left out
        raise ImportSourceError("這個資料夾不在可匯入的範圍。")
    if not path.is_dir():
        raise ImportSourceError("這不是資料夾。")
    return path


def copy_local_tree(source: Path, dest: Path, limits: ImportLimits = DEFAULT_LIMITS) -> ImportStats:
    """Copy the regular files of ``source`` into the new folder ``dest`` (a snapshot).

    Symlinks are never followed nor copied. Over a limit nothing stays behind.
    """

    with _TreeWriter(dest, limits) as writer:
        for folder, dirs, files in os.walk(source, followlinks=False,
                                           onerror=lambda exc: writer.skip("unreadable")):
            here = Path(folder)
            keep = []
            for name in sorted(dirs):
                if is_excluded(name):
                    writer.skip("excluded")
                elif (here / name).is_symlink():
                    writer.skip("link")
                else:
                    keep.append(name)
            dirs[:] = keep
            for name in sorted(files):
                _copy_file(writer, here / name, (*here.relative_to(source).parts, name))
        return writer.stats


def _copy_file(writer: _TreeWriter, path: Path, parts: tuple[str, ...]) -> None:
    if is_excluded(path.name):
        writer.skip("excluded")
        return
    try:
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode):
            writer.skip("link" if stat.S_ISLNK(mode) else "special")
            return
        # NOFOLLOW and the second look: the file may have been swapped since lstat.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        writer.skip("unreadable")
        return
    with os.fdopen(fd, "rb") as source:
        if stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            writer.add(parts, source)
        else:
            writer.skip("special")


# ---------------------------------------------------------------------------
# A public GitHub repository
# ---------------------------------------------------------------------------

_GITHUB_URL_RE = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/(?P<repo>[A-Za-z0-9._-]{1,100})"
    r"(?:/tree/(?P<ref>[^?#]+?))?/?"
)
_REF_RE = re.compile(r"[A-Za-z0-9._/+@-]{1,200}")
_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_DOWNLOAD_HOSTS = frozenset({"github.com", "codeload.github.com"})
_MAX_REDIRECTS = 3


@dataclass(frozen=True)
class GitHubSource:
    owner: str
    repo: str
    ref: str | None = None  # None: the repository's default branch


def _valid_ref(ref: str) -> bool:
    return (_REF_RE.fullmatch(ref) is not None and ".." not in ref
            and all(part not in ("", ".") for part in ref.split("/")))


def parse_github_url(url: str, ref: str | None = None) -> GitHubSource:
    """Read ``https://github.com/<owner>/<repo>[.git][/tree/<ref>][/]``; anything else is refused.

    ``frontend/src/lib/importRules.ts`` follows the same rules.
    """

    match = _GITHUB_URL_RE.fullmatch(url)
    if match is None:
        raise ImportSourceError("只接受 https://github.com/<擁有者>/<repo> 這種公開網址。")
    repo = match["repo"].removesuffix(".git")
    if repo in ("", ".", ".."):
        raise ImportSourceError("網址裡的 repo 名稱不合格。")
    in_url = match["ref"]
    ref = ref or None
    if in_url and ref and in_url != ref:
        raise ImportSourceError("網址裡的分支和另外填的分支不同，請只留一個。")
    ref = ref or in_url
    if ref is not None and not _valid_ref(ref):
        raise ImportSourceError("分支名稱不合格。")
    return GitHubSource(match["owner"], repo, ref)


async def download_github_tarball(
    source: GitHubSource,
    dest: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> str:
    """Download the repository's tarball to the new file ``dest``; returns the ref that was used.

    Redirects are followed by hand and only to GitHub's two download hosts. ``trust_env=False``: no
    credentials from ``~/.netrc`` go along. On any error the file is removed.
    """

    created = False
    try:
        async with (
            asyncio.timeout(limits.seconds),
            httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                              timeout=httpx.Timeout(15.0)) as client,
        ):
            ref = source.ref or await _default_branch(client, source)
            url = f"https://codeload.github.com/{source.owner}/{source.repo}/tar.gz/{ref}"
            for _ in range(_MAX_REDIRECTS + 1):
                # identity: what is counted is what arrives, and httpx unpacks nothing on its own
                async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                    if response.is_redirect:
                        url = _checked_redirect(url, response.headers.get("location", ""))
                        continue
                    _raise_for_status(response.status_code)
                    with dest.open("xb") as out:
                        created = True
                        size = 0
                        async for chunk in response.aiter_raw():
                            size += len(chunk)
                            if size > limits.archive_bytes:
                                raise ImportLimitError(
                                    f"下載太大，壓縮檔上限是 {limits.archive_bytes // (1024 * 1024)} MB。")
                            out.write(chunk)
                    return ref
            raise ImportSourceError("GitHub 轉址太多次。")
    except BaseException as exc:
        if created:
            dest.unlink(missing_ok=True)
        if isinstance(exc, TimeoutError):
            raise ImportLimitError(f"下載超過 {limits.seconds:g} 秒，已中止。") from None
        if isinstance(exc, httpx.HTTPError):
            raise ImportSourceError("連不上 GitHub，請稍後再試。") from exc
        raise


async def _default_branch(client: httpx.AsyncClient, source: GitHubSource) -> str:
    body = b""
    async with client.stream("GET", f"https://api.github.com/repos/{source.owner}/{source.repo}",
                             headers={"Accept-Encoding": "identity"}) as response:
        if response.is_redirect:
            raise ImportSourceError("這個 repo 已經改名或搬家，請用新的網址。")
        _raise_for_status(response.status_code)
        async for chunk in response.aiter_raw():
            body += chunk
            if len(body) > 1024 * 1024:
                raise ImportSourceError("GitHub 的回應不合格。")
    try:
        branch = httpx.Response(200, content=body).json()["default_branch"]
    except (ValueError, KeyError, TypeError):
        raise ImportSourceError("GitHub 的回應不合格。") from None
    if not isinstance(branch, str) or not _valid_ref(branch):
        raise ImportSourceError("這個 repo 的預設分支名稱不支援，請另外填分支。")
    return branch


def _raise_for_status(status: int) -> None:
    if status == 200:
        return
    if status == 404:
        raise ImportSourceError("找不到這個 repo 或分支。只支援公開的 repo。")
    if status in (403, 429):
        raise ImportSourceError("GitHub 暫時限制了請求次數，請稍後再試。")
    raise ImportSourceError(f"GitHub 回應 {status}，請稍後再試。")


def _checked_redirect(current: str, location: str) -> str:
    try:
        target = urljoin(current, location)
        parts = urlsplit(target)
        allowed = (bool(location) and parts.scheme == "https" and parts.netloc in _DOWNLOAD_HOSTS)
    except ValueError:
        allowed = False
    if not allowed:  # netloc is compared whole, so a port or user:password is refused too
        raise ImportSourceError("GitHub 轉址到不允許的位置，已中止。")
    return target


class _BoundedReader:
    """The unpacked archive for :mod:`tarfile`, refusing to go past a limit (gzip bombs)."""

    _MAX_READ = 8 * 1024 * 1024  # tarfile reads a header's extra data in one go, into memory

    def __init__(self, raw: gzip.GzipFile, limit: int) -> None:
        self._raw = raw
        self._limit = limit

    def tell(self) -> int:
        return self._raw.tell()

    def seek(self, position: int, whence: int = os.SEEK_SET) -> int:
        if whence != os.SEEK_SET or position > self._limit:
            raise ImportLimitError("壓縮檔解開後太大，已中止。")
        return self._raw.seek(position)

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > self._MAX_READ or self._raw.tell() + size > self._limit + self._MAX_READ:
            raise ImportLimitError("壓縮檔解開後太大，已中止。")
        return self._raw.read(size)


def extract_tarball(archive: Path, dest: Path, limits: ImportLimits = DEFAULT_LIMITS) -> ImportStats:
    """Write the regular files of a GitHub tarball into the new folder ``dest``.

    The first folder (``<repo>-<ref>``) is dropped. Nothing is unpacked by :mod:`tarfile` itself:
    each file is read and written here, and links, devices, absolute paths and ``..`` are left out.
    ``stats.sha`` is the commit, which git writes into the archive's header.
    """

    try:
        with (
            _TreeWriter(dest, limits) as writer,
            gzip.open(archive, "rb") as raw,
            tarfile.open(fileobj=_BoundedReader(raw, limits.unpacked_bytes), mode="r:") as tar,
        ):
            sha = tar.pax_headers.get("comment", "")
            writer.stats.sha = sha if _SHA_RE.fullmatch(sha) else None
            while (member := tar.next()) is not None:
                tar.members.clear()  # keep memory flat however many entries there are
                _extract_member(writer, tar.extractfile, member)
            return writer.stats
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, UnicodeError, RecursionError):
        raise ImportSourceError("下載的壓縮檔損壞或格式不對。") from None


def _extract_member(writer: _TreeWriter, open_member: Callable, member: tarfile.TarInfo) -> None:
    if member.isdir():
        return
    if not member.isreg():
        writer.skip("link" if member.issym() or member.islnk() else "special")
        return
    raw_parts = member.name.split("/")
    if member.name.startswith("/") or ".." in raw_parts or "\0" in member.name:
        writer.skip("unsafe")
        return
    parts = tuple(p for p in raw_parts if p not in ("", "."))[1:]
    if not parts:
        writer.skip("unsafe")
    elif any(is_excluded(p) for p in parts):
        writer.skip("excluded")
    elif member.size > writer.limits.file_bytes:
        writer.skip("large")
    else:
        with open_member(member) as source:
            writer.add(parts, source)
