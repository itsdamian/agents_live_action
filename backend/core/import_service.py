"""The import job: from an accepted request to a running project (plan section 8; Task 36).

One import at a time. Everything is prepared in ``projects/.import-<uuid>/`` (the scanner ignores
hidden folders) and moved to ``projects/<id>/`` in one rename, so a project is there completely or
not at all::

    projects/<id>/tasks.yaml   empty: work found in the imported code is never run
    projects/<id>/source/      the code

The job lives in this process. After a restart its row is marked failed and its folder removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import config
from core.importer import (
    DEFAULT_LIMITS,
    GitHubSource,
    ImportSourceError,
    ImportStats,
    copy_local_tree,
    download_github_tarball,
    extract_tarball,
    is_excluded,
    parse_github_url,
    resolve_local_source,
)
from core.stores import ImportRecord, ImportRepository, ProjectRepository
from core.task_watcher import IMPORTED_SOURCE_DIR, TASKS_FILENAME
from models.staffing import storable

logger = logging.getLogger(__name__)

EVENT_IMPORT_PROGRESS = "import:progress"
PROJECT_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
_RESERVED_IDS = frozenset({"logs"})  # projects/logs holds log files (core.project_scanner)
_WORK_PREFIX = ".import-"
_WORK_RE = re.compile(r"\.import-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MAX_LISTED_DIRS = 500


class ImportRefused(Exception):
    """A request that can not be accepted: ``status`` is the HTTP status, the text is for the user."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class _Local:
    root: Path
    relative: str


class ImportService:
    def __init__(
        self,
        *,
        projects_dir: Path,
        repo: ImportRepository,
        project_repo: ProjectRepository,
        open_project: Callable[[str], Awaitable[None]],
        publish: Callable[[str, dict], Awaitable[None]],
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        """``open_project`` starts the new project and raises when it can not be started."""

        self._projects_dir = projects_dir
        self._repo = repo
        self._project_repo = project_repo
        self._open_project = open_project
        self._publish = publish
        self._clock = clock
        self._one_at_a_time = asyncio.Semaphore(1)
        self._closing = asyncio.Lock()
        self._closed_old_rows = False
        self._jobs: set[asyncio.Task] = set()
        self._taken: set[str] = set()  # project ids of imports that are not finished
        self.transport = None  # tests put an httpx.MockTransport here
        self.limits = DEFAULT_LIMITS

    # -- lifecycle --

    async def recover(self) -> None:
        """At startup: remove what the imports of the previous process left behind.

        Their rows wait for :meth:`_close_old_rows`: a database that is not up yet must not keep the
        backend from starting.
        """

        await asyncio.to_thread(self._remove_leftovers)

    async def _close_old_rows(self) -> None:
        """Before the first use of the table: imports of the previous process are over."""

        async with self._closing:
            if self._closed_old_rows:
                return
            count = await self._repo.fail_unfinished("後端重新啟動，匯入中斷了，請再匯入一次。", self._clock())
            self._closed_old_rows = True
            if count:
                logger.warning("%d import(s) were interrupted by the restart", count)

    def _remove_leftovers(self) -> None:
        if not self._projects_dir.is_dir():
            return
        for entry in self._projects_dir.iterdir():
            if _WORK_RE.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)

    async def stop(self) -> None:
        jobs = list(self._jobs)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    # -- requests --

    async def local_dirs(self) -> dict:
        """``{"enabled", "dirs"}``: the folders directly below ``IMPORT_ROOT``."""

        root = config.get_import_root()
        if root is None:
            return {"enabled": False, "dirs": []}

        def names() -> list[str] | None:
            try:
                return sorted(e.name for e in os.scandir(root)
                              if e.is_dir(follow_symlinks=False) and not is_excluded(e.name))[:_MAX_LISTED_DIRS]
            except OSError:
                return None

        found = await asyncio.to_thread(names)
        return {"enabled": found is not None, "dirs": found or []}

    async def get(self, import_id: str) -> ImportRecord | None:
        try:
            import_id = str(uuid.UUID(import_id))
        except ValueError:
            return None
        await self._close_old_rows()
        return await self._repo.get(import_id)

    async def start(self, body: object) -> str:
        """Check a request and queue it; returns the import id. Raises :class:`ImportRefused`."""

        if not storable(body):
            raise ImportRefused(422, "請求內容含有無法儲存的字元。")
        project_id, source, stored = await self._checked(body)
        await self._close_old_rows()
        if project_id in self._taken:
            raise ImportRefused(409, f"「{project_id}」正在匯入中。")
        self._taken.add(project_id)  # no await since the check: two requests can not both get it
        import_id = str(uuid.uuid4())
        try:
            await self._repo.create(ImportRecord(
                id=import_id, project_id=project_id, source=stored, status="queued", created_at=self._clock()))
        except BaseException:
            self._taken.discard(project_id)
            raise
        job = asyncio.create_task(self._run(import_id, project_id, source, stored))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return import_id

    async def _checked(self, body: object):
        if not isinstance(body, dict) or set(body) - {"project_id", "source"}:
            raise ImportRefused(422, "請求內容不合格。")
        project_id, source = body.get("project_id"), body.get("source")
        if (not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id)
                or project_id in _RESERVED_IDS):
            raise ImportRefused(422, "專案 id 只能用小寫英文、數字和 -，開頭不能是 -，最多 50 個字。")
        if not isinstance(source, dict):
            raise ImportRefused(422, "請指定匯入來源。")
        try:
            parsed, stored = await self._checked_source(source)
        except ImportSourceError as exc:
            raise ImportRefused(422, str(exc)) from None
        if await asyncio.to_thread(os.path.lexists, self._projects_dir / project_id):
            raise ImportRefused(409, f"已經有「{project_id}」這個專案了。")
        if await self._project_repo.exists(project_id):  # its folder is gone, its history is not
            raise ImportRefused(409, f"「{project_id}」以前用過，資料庫裡還有它的紀錄，請換一個 id。")
        return project_id, parsed, stored

    @staticmethod
    async def _checked_source(source: dict) -> tuple[_Local | GitHubSource, dict]:
        kind = source.get("type")
        if kind == "local" and set(source) == {"type", "path"} and isinstance(source["path"], str):
            root = config.get_import_root()
            if root is None or not await asyncio.to_thread(root.is_dir):
                raise ImportRefused(409, "沒有設定本機匯入的資料夾（IMPORT_ROOT）。")
            await asyncio.to_thread(resolve_local_source, root, source["path"])
            return _Local(root, source["path"]), {"type": "local", "path": source["path"].rstrip("/")}
        if kind == "github" and set(source) <= {"type", "url", "ref"} and isinstance(source.get("url"), str):
            ref = source.get("ref")
            if ref is not None and not isinstance(ref, str):
                raise ImportSourceError("分支名稱不合格。")
            repo = parse_github_url(source["url"], ref)
            return repo, {"type": "github", "url": f"https://github.com/{repo.owner}/{repo.repo}", "ref": repo.ref}
        raise ImportSourceError("匯入來源不合格。")

    # -- the job --

    async def _run(self, import_id: str, project_id: str, source: _Local | GitHubSource, stored: dict) -> None:
        try:
            await self._import(import_id, project_id, source, stored)
        finally:
            self._taken.discard(project_id)

    async def _import(self, import_id: str, project_id: str, source: _Local | GitHubSource, stored: dict) -> None:
        await self._report(import_id, project_id, "queued")
        async with self._one_at_a_time:
            try:
                await self._repo.update(import_id, status="copying")
                await self._report(import_id, project_id, "copying")
                stats = await self._bring_in(import_id, project_id, source, stored)
                await self._finish(import_id, project_id, "done", stats, None)
            except ImportSourceError as exc:
                await self._finish(import_id, project_id, "failed", None, str(exc))
            except Exception:
                logger.exception("Import %s of project %s failed", import_id, project_id)
                await self._finish(import_id, project_id, "failed", None, "匯入失敗，詳情請看後端日誌。")

    async def _bring_in(self, import_id, project_id, source, stored) -> dict:
        work = self._projects_dir / f"{_WORK_PREFIX}{import_id}"
        try:
            stats = await self._prepare(work, source, stored)
            await asyncio.to_thread(self._move_into_place, work, project_id)
        except asyncio.CancelledError:
            raise  # shutting down: a copy may still be running in its thread; recover() removes the folder
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, work, True)
            raise
        try:
            await self._open_project(project_id)
        except Exception:
            logger.exception("Imported project %s does not start", project_id)
            raise ImportSourceError(f"檔案已經放進專案「{project_id}」，但專案啟動失敗，詳情請看後端日誌。") from None
        try:
            await self._project_repo.set_source(project_id, {**stored, **({"sha": stats.sha} if stats.sha else {})})
        except Exception:  # the project is there and works; only the note where it came from is missing
            logger.exception("Could not record the source of project %s", project_id)
        logger.info("Imported project %s: %d file(s), %d byte(s)", project_id, stats.files, stats.bytes)
        return stats.as_dict()

    async def _prepare(self, work: Path, source: _Local | GitHubSource, stored: dict) -> ImportStats:
        await asyncio.to_thread(work.mkdir, parents=True)
        code = work / IMPORTED_SOURCE_DIR
        if isinstance(source, _Local):
            # Resolved again: the folder may have changed while the import waited for its turn.
            folder = await asyncio.to_thread(resolve_local_source, source.root, source.relative)
            stats = await asyncio.to_thread(copy_local_tree, folder, code, self.limits)
        else:
            archive = work / "download.tar.gz"
            stored["ref"] = await download_github_tarball(
                source, archive, transport=self.transport, limits=self.limits)
            stats = await asyncio.to_thread(extract_tarball, archive, code, self.limits)
            await asyncio.to_thread(archive.unlink)
        if stats.files == 0:
            raise ImportSourceError("沒有可以匯入的檔案。")
        await asyncio.to_thread((work / TASKS_FILENAME).write_text, "tasks: []\n", "utf-8")
        return stats

    def _move_into_place(self, work: Path, project_id: str) -> None:
        target = self._projects_dir / project_id
        if os.path.lexists(target):  # made by hand meanwhile
            raise ImportSourceError(f"已經有「{project_id}」這個專案了。")
        os.rename(work, target)

    async def _finish(self, import_id, project_id, status, stats, error) -> None:
        await self._repo.update(import_id, status=status, stats=stats, error=error, finished_at=self._clock())
        self._taken.discard(project_id)  # whoever hears "failed" may use the id again at once
        await self._report(import_id, project_id, status, stats, error)

    async def _report(self, import_id, project_id, status, stats=None, error=None) -> None:
        data = {"import_id": import_id, "project_id": project_id, "status": status, "stats": stats}
        if error is not None:
            data["error"] = error
        with contextlib.suppress(Exception):  # a client that went away never fails an import
            await self._publish(EVENT_IMPORT_PROGRESS, data)
