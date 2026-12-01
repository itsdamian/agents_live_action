"""Built-in execution templates (plan E5). Program constants, served by ``GET /api/execution/templates``."""

from __future__ import annotations

import os
from typing import Any

from core.execution.settings import ExecutionSettings, ExecutionSettingsError, parse_execution_settings

# Pinned by digest (the multi-arch index of golang:1.27-bookworm, looked up 2026-12-01).
GO_IMAGE = (
    "golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34"
)

_GO: dict[str, Any] = {
    "enabled": False,
    "template": "go",
    "image": GO_IMAGE,
    "env": {
        "GOPROXY": "off",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-mod=mod",
        "HOME": "/tmp",
        "GOCACHE": "/tmp/gocache",
    },
    "commands": [
        {"argv": ["gofmt", "-l", "."], "required": True, "timeout_s": 60, "fail_on_output": True},
        {"argv": ["go", "build", "./..."], "required": True, "timeout_s": 120},
        {"argv": ["go", "vet", "./..."], "required": True, "timeout_s": 120},
        {"argv": ["go", "test", "./..."], "required": True, "timeout_s": 180},
    ],
    "total_timeout_s": 300,
    "exclude": [],
    "suggest_allow": ["go", "gofmt"],
    "max_suggested": 3,
}

_TEMPLATES: dict[str, dict[str, Any]] = {"go": _GO}


def template_names() -> list[str]:
    return list(_TEMPLATES)


def get_template(name: str) -> ExecutionSettings:
    """A fresh validated copy of a template; raises ``ExecutionSettingsError`` for unknown names."""

    raw = _TEMPLATES.get(name)
    if raw is None:
        raise ExecutionSettingsError(f"沒有這個範本：{name!r}（可用：{', '.join(_TEMPLATES)}）")
    return parse_execution_settings(raw)


def list_templates() -> list[dict[str, Any]]:
    return [{"name": n, **get_template(n).model_dump()} for n in _TEMPLATES]


def template_images() -> list[str]:
    return [t["image"] for t in _TEMPLATES.values()]


def image_allowlist() -> list[str]:
    """Images a project may use: the templates' images plus ``RUNNER_IMAGE_ALLOWLIST`` if the
    backend sees it. The runner checks again; this check only gives a friendlier error."""

    extra = [s.strip() for s in (os.environ.get("RUNNER_IMAGE_ALLOWLIST") or "").split(",") if s.strip()]
    return template_images() + [i for i in extra if i not in template_images()]


def check_image_allowed(image: str) -> None:
    allowed = image_allowlist()
    if image not in allowed:
        raise ExecutionSettingsError(f"映像檔不在允許清單內：{image!r}（允許：{', '.join(allowed)}）")


def validate_project_execution(raw: Any) -> ExecutionSettings:
    """Full check used before saving: structure rules plus the image allowlist when enabled."""

    settings = parse_execution_settings(raw)
    if settings.enabled:
        check_image_allowed(settings.image)
    return settings
