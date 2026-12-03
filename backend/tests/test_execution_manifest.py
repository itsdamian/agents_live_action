"""File manifest parsing (execution-station Task 10)."""

from __future__ import annotations

import json

import pytest

from core.execution.manifest import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    check_path,
    parse_manifest,
)


def fb(path, body="x := 1", lang="go"):
    return f"```{lang} path={path}\n{body}\n```\n"


def test_basic_file_and_trailing_newline():
    m = parse_manifest(["Intro\n" + fb("core/a.go", "package core")])
    assert m.files == {"core/a.go": "package core\n"}
    assert not m.empty and not m.rejected


def test_block_without_path_not_in_workspace():
    m = parse_manifest(["```go\npackage main\n```\n"])
    assert m.empty and not m.rejected


def test_no_blocks_is_empty():
    assert parse_manifest(["just prose"]).empty
    assert parse_manifest([]).empty
    assert parse_manifest([""]).empty


@pytest.mark.parametrize(
    "path",
    ["../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b.go", "\\x", ".env", ".env.local", "a/.env",
     ".git/config", "a/.git/x", "agents/a.yaml", "deliverables/1.md", "logs/x.log", "dir/", ""],
)
def test_rejected_paths(path):
    m = parse_manifest([fb(path or '""')])
    assert m.empty and len(m.rejected) == 1 and m.rejected[0].reason


def test_ac7_cases_collected_in_rejected_list():
    m = parse_manifest([fb("ok.go") + fb("../x") + fb("/abs") + fb(".env")])
    assert list(m.files) == ["ok.go"]
    assert [r.path for r in m.rejected] == ["../x", "/abs", ".env"]


@pytest.mark.parametrize(
    "raw,norm", [("./a.go", "a.go"), ("a//b.go", "a/b.go"), ("src/./b.go", "src/b.go"), ("envs/main.go", "envs/main.go"),
                 ("my.environment", "my.environment"), ("pkg/agents/x.go", "pkg/agents/x.go")]
)
def test_normalised_and_allowed(raw, norm):
    assert check_path(raw) == (norm, None)


def test_quoted_path_and_extra_attrs():
    m = parse_manifest(['```go title=x path="my dir/a.go"\nA\n```\n', "```go path='b.go'\nB\n```\n"])
    assert set(m.files) == {"my dir/a.go", "b.go"}


def test_later_make_overrides_earlier():
    m = parse_manifest([fb("a.go", "v1") + fb("b.go", "b"), fb("a.go", "v2")])
    assert m.files == {"a.go": "v2\n", "b.go": "b\n"}


def test_unclosed_block_ignored():
    m = parse_manifest(["```go path=a.go\npackage a\n"])
    assert m.empty


def test_crlf_input():
    m = parse_manifest(["```go path=a.go\r\nx\r\n```\r\n"])
    assert m.files == {"a.go": "x\n"}


def test_size_limits():
    big = "a" * (MAX_FILE_BYTES + 1)
    m = parse_manifest([fb("big.go", big), fb("ok.go")])
    assert list(m.files) == ["ok.go"] and "KB" in m.rejected[0].reason
    exact = "a" * (MAX_FILE_BYTES - 1)  # plus trailing newline = limit
    assert "e.go" in parse_manifest([fb("e.go", exact)]).files


def test_total_size_limit():
    chunk = "a" * (MAX_FILE_BYTES - 1)
    n = MAX_TOTAL_BYTES // MAX_FILE_BYTES
    m = parse_manifest(["".join(fb(f"f{i}.go", chunk) for i in range(n + 1))])
    assert len(m.files) == n and "MB" in m.rejected[0].reason


def test_file_count_limit_but_override_allowed():
    text = "".join(fb(f"f{i}.go", "x") for i in range(MAX_FILES + 1))
    m = parse_manifest([text])
    assert len(m.files) == MAX_FILES and "200" in m.rejected[0].reason
    m2 = parse_manifest([text + fb("f0.go", "new")])
    assert m2.files["f0.go"] == "new\n"


# ---- commands ----


def cmds(*argvs):
    return f"```run-commands\n{json.dumps(list(argvs))}\n```\n"


def test_suggested_commands_allowlist_and_cap():
    text = fb("a.go") + cmds(["go", "build"], ["rm", "-rf", "/"], ["go", "vet"], ["gofmt", "-l"], ["go", "test"])
    m = parse_manifest([text], allow=["go", "gofmt"], max_suggested=3)
    assert m.runnable_commands == [["go", "build"], ["go", "vet"], ["gofmt", "-l"]]
    by = {tuple(c.argv): c for c in m.commands}
    assert by[("rm", "-rf", "/")].skip_reason == "未執行：不在允許清單"
    assert "上限" in by[("go", "test")].skip_reason


def test_no_allowlist_runs_nothing():
    m = parse_manifest([cmds(["go", "build"])])
    assert m.runnable_commands == [] and m.commands[0].run is False


def test_path_in_argv0_not_allowed():
    m = parse_manifest([cmds(["./go", "build"])], allow=["go"])
    assert m.runnable_commands == []


def test_commands_deduped_across_makes():
    m = parse_manifest([cmds(["go", "build"]), cmds(["go", "build"], ["go", "vet"])], allow=["go"])
    assert m.runnable_commands == [["go", "build"], ["go", "vet"]]


@pytest.mark.parametrize("body", ["not json", '{"a":1}', "[]"])
def test_bad_commands_block_ignored(body):
    m = parse_manifest([f"```run-commands\n{body}\n```\n" + fb("a.go")], allow=["go"])
    assert m.commands == [] and not m.empty
    assert (body == "[]") or m.notes


def test_bad_items_skipped_with_note():
    m = parse_manifest([cmds(["go", ""], "go build", [], ["go", "vet"])], allow=["go"])
    assert m.runnable_commands == [["go", "vet"]] and len(m.notes) == 3


def test_run_commands_block_is_not_a_file_even_with_path():
    m = parse_manifest(["```run-commands path=x\n[]\n```\n"])
    assert m.empty
