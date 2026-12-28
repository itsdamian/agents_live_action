"""Execution settings validation, Go template and runner env config (execution-station Task 9)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import config
from core.execution import templates
from core.execution.settings import (
    ExecutionSettingsError,
    parse_execution_settings,
)


def _cmd(**kw):
    return {"argv": ["go", "build", "./..."], "required": True, "timeout_s": 60, **kw}


def _enabled(**kw):
    base = {"enabled": True, "image": templates.GO_IMAGE, "commands": [_cmd()]}
    base.update(kw)
    return base


def test_empty_and_none_give_disabled_default():
    for raw in (None, {}):
        s = parse_execution_settings(raw)
        assert s.enabled is False and s.commands == []


def test_non_object_rejected():
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings([1])


def test_unknown_key_rejected():
    with pytest.raises(ExecutionSettingsError, match="bogus"):
        parse_execution_settings({"bogus": 1})


@pytest.mark.parametrize("argv", [["go"], ["a"] * 32])
def test_argv_valid(argv):
    assert parse_execution_settings(_enabled(commands=[_cmd(argv=argv)])).commands[0].argv == argv


@pytest.mark.parametrize("argv", [[], ["a"] * 33, [""], ["go", "  "], ["go", 1]])
def test_argv_invalid(argv):
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(commands=[_cmd(argv=argv)]))


def test_command_count_limit():
    parse_execution_settings(_enabled(commands=[_cmd()] * 10))
    with pytest.raises(ExecutionSettingsError, match="10"):
        parse_execution_settings(_enabled(commands=[_cmd()] * 11))


@pytest.mark.parametrize("t", [1, 600])
def test_timeout_valid(t):
    assert parse_execution_settings(_enabled(commands=[_cmd(timeout_s=t)])).commands[0].timeout_s == t


@pytest.mark.parametrize("t", [0, -1, 601])
def test_timeout_invalid(t):
    with pytest.raises(ExecutionSettingsError, match="timeout_s"):
        parse_execution_settings(_enabled(commands=[_cmd(timeout_s=t)]))


@pytest.mark.parametrize("t", [1, 1200])
def test_total_timeout_valid(t):
    assert parse_execution_settings(_enabled(total_timeout_s=t)).total_timeout_s == t


@pytest.mark.parametrize("t", [0, 1201])
def test_total_timeout_invalid(t):
    with pytest.raises(ExecutionSettingsError, match="total_timeout_s"):
        parse_execution_settings(_enabled(total_timeout_s=t))


@pytest.mark.parametrize("key", ["GOPROXY", "HOME", "_X1", "KEYBOARD", "TOKENIZER"])
def test_env_valid(key):
    assert key in parse_execution_settings(_enabled(env={key: "v"})).env


@pytest.mark.parametrize(
    "key", ["API_KEY", "github_token", "DB_SECRET", "ANTHROPIC_API_KEY", "1BAD", "A-B", ""]
)
def test_env_invalid(key):
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(env={key: "v"}))


def test_env_value_must_be_string():
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(env={"A": 1}))


def test_enabled_requires_image_and_required_command():
    with pytest.raises(ExecutionSettingsError, match="image"):
        parse_execution_settings(_enabled(image=""))
    with pytest.raises(ExecutionSettingsError, match="必要指令"):
        parse_execution_settings(_enabled(commands=[]))
    with pytest.raises(ExecutionSettingsError, match="必要指令"):
        parse_execution_settings(_enabled(commands=[_cmd(required=False)]))
    # disabled settings may be incomplete
    assert parse_execution_settings({"enabled": False}).enabled is False


def test_image_no_whitespace():
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(image="go lang"))


@pytest.mark.parametrize("n", [0, 10])
def test_max_suggested_valid(n):
    assert parse_execution_settings(_enabled(max_suggested=n)).max_suggested == n


@pytest.mark.parametrize("n", [-1, 11])
def test_max_suggested_invalid(n):
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(max_suggested=n))


def test_string_lists_reject_blank():
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(exclude=[""]))
    with pytest.raises(ExecutionSettingsError):
        parse_execution_settings(_enabled(suggest_allow=[" "]))


def test_error_message_names_the_field():
    with pytest.raises(ExecutionSettingsError) as ei:
        parse_execution_settings(_enabled(commands=[_cmd(timeout_s=9999)]))
    assert "commands.0.timeout_s" in str(ei.value)


# ---- Go template ----


def test_go_template_passes_own_validation():
    s = templates.get_template("go")
    assert s.template == "go" and s.image == templates.GO_IMAGE
    assert [c.argv for c in s.commands] == [
        ["gofmt", "-l", "."], ["go", "build", "./..."], ["go", "vet", "./..."], ["go", "test", "./..."],
    ]
    assert s.commands[0].fail_on_output is True
    assert s.env["GOPROXY"] == "off" and s.env["GOTOOLCHAIN"] == "local"
    # enabling the template as-is is valid and its image is allowed
    raw = s.model_dump()
    raw["enabled"] = True
    assert templates.validate_project_execution(raw).enabled is True


def test_go_image_is_pinned_by_digest():
    assert re.fullmatch(r"golang:[\w.\-]+@sha256:[0-9a-f]{64}", templates.GO_IMAGE)


def test_get_template_returns_independent_copies():
    a = templates.get_template("go")
    a.env["X"] = "1"
    assert "X" not in templates.get_template("go").env


def test_unknown_template():
    with pytest.raises(ExecutionSettingsError, match="cobol"):
        templates.get_template("cobol")


def test_list_templates_shape():
    items = templates.list_templates()
    assert [t["name"] for t in items] == templates.template_names()
    assert items[0]["image"] == templates.GO_IMAGE


# ---- image allowlist ----


def test_validate_rejects_image_outside_allowlist(monkeypatch):
    monkeypatch.delenv("RUNNER_IMAGE_ALLOWLIST", raising=False)
    with pytest.raises(ExecutionSettingsError, match="允許清單"):
        templates.validate_project_execution(_enabled(image="alpine:3.20"))


def test_disabled_settings_skip_allowlist(monkeypatch):
    monkeypatch.delenv("RUNNER_IMAGE_ALLOWLIST", raising=False)
    assert templates.validate_project_execution({"enabled": False, "image": "alpine:3.20"})


def test_allowlist_extended_by_env(monkeypatch):
    monkeypatch.setenv("RUNNER_IMAGE_ALLOWLIST", "alpine:3.20, , busybox:1")
    assert templates.image_allowlist() == [*templates.template_images(), "alpine:3.20", "busybox:1"]
    assert templates.validate_project_execution(_enabled(image="alpine:3.20")).image == "alpine:3.20"


def test_runner_builtin_images_match_templates():
    runner_app = Path(__file__).resolve().parents[2] / "runner" / "app.py"
    text = runner_app.read_text()
    block = re.search(r"BUILTIN_IMAGES = \[(.*?)\]", text, re.S).group(1)
    assert re.findall(r'"([^"]+)"', block) == templates.template_images()


# ---- runner config ----


def test_runner_mode_defaults_to_off(monkeypatch):
    monkeypatch.delenv("RUNNER_MODE", raising=False)
    assert config.get_runner_mode() == "off"


@pytest.mark.parametrize("raw,expected", [("remote", "remote"), (" FAKE ", "fake"), ("off", "off"), ("", "off"), ("bogus", "off")])
def test_runner_mode_values(monkeypatch, raw, expected):
    monkeypatch.setenv("RUNNER_MODE", raw)
    assert config.get_runner_mode() == expected


def test_runner_url_and_token_file(monkeypatch):
    monkeypatch.delenv("RUNNER_URL", raising=False)
    monkeypatch.delenv("RUNNER_TOKEN_FILE", raising=False)
    assert config.get_runner_url() == ""
    assert config.get_runner_token_file() == "/run/runner-secret/token"
    monkeypatch.setenv("RUNNER_URL", "http://runner:8000/")
    monkeypatch.setenv("RUNNER_TOKEN_FILE", "/x/t")
    assert config.get_runner_url() == "http://runner:8000"
    assert config.get_runner_token_file() == "/x/t"


@pytest.mark.parametrize("fn,var", [(config.is_fake_runner_fail_first, "FAKE_RUNNER_FAIL_FIRST"), (config.is_mock_run_fail_first, "MOCK_RUN_FAIL_FIRST")])
def test_fail_first_flags(monkeypatch, fn, var):
    monkeypatch.delenv(var, raising=False)
    assert fn() is False
    for v in ("1", "true", "YES"):
        monkeypatch.setenv(var, v)
        assert fn() is True
    monkeypatch.setenv(var, "0")
    assert fn() is False
