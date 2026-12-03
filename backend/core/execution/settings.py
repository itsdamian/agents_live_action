"""Per-project execution settings (``projects.settings.execution``, plan E5).

Pure validation: no I/O. ``parse_execution_settings`` turns the stored JSON into a model and
raises ``ExecutionSettingsError`` with a readable message for anything out of bounds.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MAX_ARGV = 32
MAX_COMMANDS = 10
MAX_COMMAND_TIMEOUT_S = 600
MAX_TOTAL_TIMEOUT_S = 1200
MAX_SUGGESTED = 10
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET")


class ExecutionSettingsError(ValueError):
    """Settings failed validation; the message is meant for the user.

    ``errors`` is the same information as ``[{"field", "message"}]`` for API answers.
    """

    def __init__(self, message: str, errors: list[dict] | None = None) -> None:
        super().__init__(message)
        self.errors = errors if errors is not None else [{"field": "execution", "message": message}]


class ExecutionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str]
    required: bool = True
    timeout_s: int = 120
    # Exit code 0 with any output still fails (gofmt -l convention).
    fail_on_output: bool = False

    @field_validator("argv")
    @classmethod
    def _argv(cls, v: list[str]) -> list[str]:
        if not 1 <= len(v) <= MAX_ARGV:
            raise ValueError(f"argv 必須有 1 到 {MAX_ARGV} 個項目")
        if any(not isinstance(a, str) or not a.strip() for a in v):
            raise ValueError("argv 的每個項目都必須是非空字串")
        return v

    @field_validator("timeout_s")
    @classmethod
    def _timeout(cls, v: int) -> int:
        if not 1 <= v <= MAX_COMMAND_TIMEOUT_S:
            raise ValueError(f"timeout_s 必須在 1 到 {MAX_COMMAND_TIMEOUT_S} 秒之間")
        return v


class ExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    template: str | None = "go"
    image: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    commands: list[ExecutionCommand] = Field(default_factory=list)
    total_timeout_s: int = 300
    exclude: list[str] = Field(default_factory=list)
    suggest_allow: list[str] = Field(default_factory=list)
    max_suggested: int = 3

    @field_validator("image")
    @classmethod
    def _image(cls, v: str) -> str:
        if v != v.strip() or any(c.isspace() for c in v):
            raise ValueError("image 不可含空白")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        for key, value in v.items():
            if not _ENV_NAME.match(key):
                raise ValueError(f"環境變數名稱不合法：{key!r}")
            if key.upper().endswith(_SECRET_SUFFIXES):
                raise ValueError(f"環境變數 {key} 看起來是金鑰（*_KEY／*_TOKEN／*_SECRET），不可放進沙盒")
            if not isinstance(value, str):
                raise ValueError(f"環境變數 {key} 的值必須是字串")
        return v

    @field_validator("commands")
    @classmethod
    def _commands(cls, v: list[ExecutionCommand]) -> list[ExecutionCommand]:
        if len(v) > MAX_COMMANDS:
            raise ValueError(f"指令最多 {MAX_COMMANDS} 個")
        return v

    @field_validator("total_timeout_s")
    @classmethod
    def _total(cls, v: int) -> int:
        if not 1 <= v <= MAX_TOTAL_TIMEOUT_S:
            raise ValueError(f"total_timeout_s 必須在 1 到 {MAX_TOTAL_TIMEOUT_S} 秒之間")
        return v

    @field_validator("exclude", "suggest_allow")
    @classmethod
    def _strings(cls, v: list[str]) -> list[str]:
        if any(not isinstance(s, str) or not s.strip() for s in v):
            raise ValueError("清單項目必須是非空字串")
        return v

    @field_validator("max_suggested")
    @classmethod
    def _max_suggested(cls, v: int) -> int:
        if not 0 <= v <= MAX_SUGGESTED:
            raise ValueError(f"max_suggested 必須在 0 到 {MAX_SUGGESTED} 之間")
        return v

    @model_validator(mode="after")
    def _enabled_needs_work(self) -> "ExecutionSettings":
        if self.enabled:
            if not self.image:
                raise ValueError("啟用執行站時必須指定 image")
            if not any(c.required for c in self.commands):
                raise ValueError("啟用執行站時至少要有一個必要指令")
        return self


def _field_errors(err: ValidationError) -> list[dict]:
    return [
        {"field": ".".join(str(p) for p in e["loc"]) or "execution", "message": e["msg"].removeprefix("Value error, ")}
        for e in err.errors()
    ]


def _format(errors: list[dict]) -> str:
    return "；".join(f"{e['field']}: {e['message']}" if e["field"] != "execution" else e["message"] for e in errors)


def parse_execution_settings(raw: Any) -> ExecutionSettings:
    """Validate stored/submitted settings; ``None`` or ``{}`` give the disabled default."""

    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ExecutionSettingsError("execution 設定必須是物件")
    try:
        return ExecutionSettings.model_validate(raw)
    except ValidationError as err:
        errors = _field_errors(err)
        raise ExecutionSettingsError(_format(errors), errors) from err
