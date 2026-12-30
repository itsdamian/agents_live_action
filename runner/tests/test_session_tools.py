"""The subagent limit hook (plan S6) and the fake Claude server the session tests run against."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "runner" / "images" / "claude-cli" / "guard.sh"


def guard(state: Path, action: str, call: str, limit: int = 3) -> subprocess.CompletedProcess:
    # The prompt holds a fake id: only the real key counts.
    event = json.dumps({"tool_input": {"prompt": 'x "tool_use_id":"fake" y'}, "tool_use_id": call}, separators=(",", ":"))
    return subprocess.run(
        ["sh", str(GUARD), action], input=event, text=True, capture_output=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", "ALA_STATE_DIR": str(state), "ALA_MAX_AGENTS": str(limit)},
    )


def test_calls_at_the_same_moment_never_pass_the_limit(tmp_path):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: guard(tmp_path, "take", f"toolu_{i}").returncode, range(8)))
    assert sorted(codes) == [0] * 3 + [2] * 5
    assert len(list((tmp_path / "agents").glob("toolu_*"))) == 3


def test_a_subagent_that_did_not_start_gives_its_place_back(tmp_path):
    assert guard(tmp_path, "take", "toolu_a", limit=1).returncode == 0
    refused = guard(tmp_path, "take", "toolu_b", limit=1)
    assert refused.returncode == 2 and "1 subagents in total" in refused.stderr
    guard(tmp_path, "release", "toolu_a", limit=1)
    assert guard(tmp_path, "take", "toolu_c", limit=1).returncode == 0


def test_zero_allows_no_subagent(tmp_path):
    assert guard(tmp_path, "take", "toolu_a", limit=0).returncode == 2


@pytest.fixture
def fake_claude():
    spec = importlib.util.spec_from_file_location("fake_claude_server", ROOT / "tools" / "fake_claude" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = module.serve(host="127.0.0.1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1/messages"
    server.shutdown()
    server.server_close()


def ask(url: str, messages: list[dict], **more) -> str:
    body = json.dumps({"model": "claude-sonnet-5-6", "messages": messages, **more}).encode()
    with urllib.request.urlopen(urllib.request.Request(url, body), timeout=10) as reply:
        return reply.read().decode()


def test_the_fake_server_follows_the_newest_script(fake_claude):
    script = lambda text: {"role": "user", "content": 'FAKE{"steps": [{"text": "%s", "usage": {"output_tokens": 7}}]}' % text}
    first = json.loads(ask(fake_claude, [script("one")]))
    assert first["content"][0]["text"] == "one" and first["usage"]["output_tokens"] == 7
    said = {"role": "assistant", "content": first["content"]}
    assert json.loads(ask(fake_claude, [script("one"), said, {"role": "user", "content": "go on"}]))["content"][0]["text"] == "done"
    assert json.loads(ask(fake_claude, [script("one"), said, script("two")]))["content"][0]["text"] == "two"
    stream = ask(fake_claude, [script("one")], stream=True)
    assert stream.index("message_start") < stream.index('"text": "one"') < stream.index("message_stop")
