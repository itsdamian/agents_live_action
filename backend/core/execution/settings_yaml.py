"""``projects/<p>/execution.yaml``: optional initial execution settings (plan E5).

Imported once, the first time the project is loaded without ``projects.settings.execution``
(like ``agents/*.yaml``); from then on the database is the truth and the file is ignored. The file
is a mapping of the settings fields; ``template: go`` alone fills in everything else from that
template, and any field given overrides the template's.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from core.execution import templates
from core.execution.settings import ExecutionSettings, ExecutionSettingsError

logger = logging.getLogger(__name__)

FILE_NAME = "execution.yaml"


def read_execution_file(project_path: str | Path) -> ExecutionSettings | None:
    """The settings in ``execution.yaml``, or ``None`` when there is no (usable) file.

    An unusable file (bad YAML, invalid settings, image not allowed) is logged and skipped: the
    project then simply starts without execution until the file is fixed.
    """

    path = Path(project_path) / FILE_NAME
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ExecutionSettingsError("execution.yaml 的內容必須是欄位對照（mapping）")
        base: dict = {}
        if isinstance(raw.get("template"), str):
            base = templates.get_template(raw["template"]).model_dump()
        return templates.validate_project_execution({**base, **raw})
    except (yaml.YAMLError, OSError, ExecutionSettingsError) as exc:
        logger.warning("Ignoring %s: %s", path, exc)
        return None


async def import_execution_file(project_id: str, project_path: str | Path, project_repo) -> bool:
    """Store ``execution.yaml`` as the project's settings if it has none yet; ``True`` if imported."""

    settings = await project_repo.get_settings(project_id)
    if settings is None or "execution" in settings:
        return False  # no project row yet, or the database already has settings: it wins
    parsed = read_execution_file(project_path)
    if parsed is None:
        return False
    await project_repo.set_execution(project_id, parsed.model_dump())
    logger.info("Imported %s for project %s", FILE_NAME, project_id)
    return True
