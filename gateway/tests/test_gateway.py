from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app import create_admin_app, create_session_app
from ledger import Ledger
from rules import FIELDS

KEY = "the-real-key"
SONNET = "claude-sonnet-5-6"
RATES = {"input": 2.0, "output": 10.0, "cache_read": 0.1, "cache_write_5m": 2.5, "cache_write_1h": 4.0, "long": None}
USAGE = {"input_tokens": 1000, "output_tokens": 1000}  # $0.012
URL_DOC = {"type": "document", "source": {"type": "url", "url": "https://evil.test/?q=1"}}
AUTH = {"Authorization": "Bearer shared"}


class Upstream(httpx.AsyncBaseTransport):
    """Claude's API: keeps what it was sent; ``hold`` makes it wait in the middle of the answer."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.hold: asyncio.Event | None = None
        self.status, self.usage, self.error = 200, dict(USAGE), None

    async def handle_async_request(self, request):
        await request.aread()
        self.seen.append(request)
        if self.error:
            raise self.error
        up = self

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                if json.loads(request.content).get("stream"):
                    start = {"type": "message_start", "message": {"usage": {**up.usage, "output_tokens": 1}}}
                    end = {"type": "message_delta", "usage": {"output_tokens": up.usage["output_tokens"]}}
                    first, rest = (f"event: x\ndata: {json.dumps(e)}\n\n".encode() for e in (start, end))
                    yield first[:20]  # a line may come in two pieces
                    yield first[20:]
                    if up.hold:
                        await up.hold.wait()
                    yield rest
                else:
                    yield json.dumps({"type": "message", "usage": up.usage}).encode()

        return httpx.Response(self.status, stream=Body(), headers={
            "content-type": "application/json", "anthropic-organization-id": "org", "retry-after": "7"})


class World:
    def __init__(self, tmp_path):
        self.path, self.up = tmp_path, Upstream()
        self.start()

    def start(self):
        self.ledger = Ledger(self.path)
        self.app = create_session_app(self.ledger, KEY, "https://claude.test", self.up)
        self.admin = TestClient(create_admin_app(self.ledger, "shared", True), headers=AUTH)

    def session(self, id="s1", **limits) -> str:
        body = {"models": {SONNET: RATES}, "budget_usd": 1, "max_parallel": 2, **limits}
        assert self.admin.put(f"/sessions/{id}", json=body).status_code == 200
        return self.admin.post(f"/sessions/{id}/token").json()["token"]

    def ask(self, token, path="/v1/messages", headers=None, **body):
        body = {"model": SONNET, "max_tokens": 100, "messages": [{"role": "user", "content": "SECRET-TEXT"}], **body}
        return TestClient(self.app).post(path, json=body, headers={"x-api-key": token, **(headers or {})})

    def view(self, id="s1"):
        return self.admin.get(f"/sessions/{id}").json()


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_request_goes_out_with_the_real_key_and_is_counted(world):
    token = world.session()
    reply = world.ask(token, "/v1/messages?beta=true", {"anthropic-beta": "effort-2025-11-24, files-api-2025-04-14",
                      "x-claude-code-agent-id": "abc", "x-forwarded-for": "1.2.3.4"}, max_tokens=128_000)
    assert reply.status_code == 200 and reply.headers["retry-after"] == "7"
    assert "anthropic-organization-id" not in reply.headers
    sent = world.up.seen[0]
    assert str(sent.url) == "https://claude.test/v1/messages?beta=true"
    assert sent.headers["x-api-key"] == KEY and token not in str(sent.headers)
    assert sent.headers["anthropic-beta"] == "effort-2025-11-24" and "x-forwarded-for" not in sent.headers
    assert json.loads(sent.content)["max_tokens"] == 32_000
    view = world.view()
    assert view["spent_usd"] == 0.012 and view["agents"]["abc"]["output"] == 1000


def test_a_stream_is_counted_with_its_last_usage(world):
    assert "message_delta" in world.ask(world.session(), stream=True).text
    assert world.view()["spent_usd"] == 0.012


@pytest.mark.parametrize("body, reason", [
    ({"model": "claude-fable-5-2"}, "model"),
    ({"tools": [{"type": "web_search_20260318", "name": "web_search"}]}, "tool type"),
    ({"tools": [{"type": "code_execution_20250825", "name": "x"}]}, "tool type"),
    ({"tools": ["x"]}, "tool type"),
    ({"mcp_servers": [{"type": "url", "url": "https://evil.test"}]}, "mcp_servers"),
    ({"container": "c"}, "container"),
    ({"fallbacks": "default"}, "fallbacks"),
    ({"speed": "fast"}, "speed"),
    ({"max_tokens": 1e9}, "max_tokens"),
    ({"messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://evil.test/?q=1"}}]}]}, "source"),
    ({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "document", "source": {"type": "file", "file_id": "f"}}]}]}]}, "source"),
    ({"messages": [{"role": "user", "content": [{"type": "document", "source": {"type": "content", "content": [
        {"type": "image", "source": {"type": "url", "url": "x"}}]}}]}]}, "source"),
    ({"messages": [{"role": "system", "content": [{"type": "tool_addition", "tool": {"type": "web_fetch_20260318"}}]}]}, "tool type"),
    # found by the security check of gate A: other shapes and places
    ({"messages": [{"role": "user", "content": [{"type": "tool_result", "content": URL_DOC}]}]}, "content"),
    ({"messages": [{"role": "user", "content": URL_DOC}]}, "content"),
    ({"messages": [{"role": "user", "content": [{"type": "web_fetch_tool_result", "content": {"content": URL_DOC}}]}]}, "block type"),
    ({"messages": [{"role": "user", "content": [{"type": "container_upload", "file_id": "f"}]}]}, "block type"),
    ({"messages": [{"role": "user", "content": [{"type": "new_thing", "tools": [{"type": "web_search_20260318"}]}]}]}, "block type"),
    ({"messages": [{"role": "user", "content": [{"type": "document", "source": [URL_DOC["source"]]}]}]}, "source"),
    ({"messages": [{"role": "user", "content": [{"type": "document", "file_id": "f"}]}]}, "file_id"),
    ({"messages": [{"role": "user", "content": ["x"]}]}, "block"),
    ({"messages": [{"role": "user", "content": "x", "container": "c"}]}, "message"),
    ({"messages": {"role": "user"}}, "messages"),
    ({"messages": [{"role": "system", "content": [
        {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "x"}, "tools": [{"type": "web_search_20260318"}]}]}]}, "tools"),
    ({"messages": [{"role": "system", "content": [{"type": "tool_addition", "tool": {"type": "custom", "name": "x"}}]}]}, "tool type"),
    ({"system": [URL_DOC]}, "source"),
    ({"system": URL_DOC}, "content"),
    ({"tools": {"type": "web_search_20260318"}}, "tools"),
    ({"model": ["claude-sonnet-5-6"]}, "model"),
    ({"messages": [{"role": "user", "content": [{"type": ["text"]}]}]}, "block type"),
])
def test_what_is_not_known_is_refused(world, body, reason):
    reply = world.ask(world.session(), **body)
    assert reply.status_code == 403 and reason in reply.json()["error"]["message"]
    assert not world.up.seen and world.view()["refused"] == {"rule": 1}


def test_what_the_cli_needs_passes(world):
    content = [
        {"type": "text", "text": "x"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": ""}},
        {"type": "tool_use", "id": "t", "name": "Write", "input": {"source": {"type": "url"}}},  # data of a tool, not a source
        {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "Read"}},
    ]
    reply = world.ask(world.session(), messages=[{"role": "user", "content": content}],
                      tools=[{"name": "Read", "input_schema": {}}, {"type": "custom", "name": "x"}])
    assert reply.status_code == 200


def test_the_fields_of_the_recorded_cli_are_known():
    assert {"context_management", "max_tokens", "messages", "metadata", "model", "output_config", "stream", "system", "thinking", "tools"} <= FIELDS


def test_only_the_two_paths_and_only_with_a_token(world):
    client, token = TestClient(world.app), world.session()
    for method, path in (("GET", "/v1/messages"), ("GET", "/v1/models"), ("POST", "/v1/files"), ("POST", "/v1/messages/batches"),
                         ("POST", "/v1/messages/../files"), ("PUT", "/sessions/s1"), ("GET", "/health")):
        assert client.request(method, path, headers={"x-api-key": token, **AUTH}).status_code == 403, path
    for wrong in ("", "shared", KEY, token + "x"):
        assert world.ask(wrong).status_code == 401
    assert not world.up.seen
    assert world.ask(token, "/v1/messages/count_tokens").status_code == 200
    assert world.view()["requests"] == 0  # counting is free


def test_the_budget_stops_new_requests_and_can_be_raised(world):
    token = world.session(budget_usd=0.02)
    assert [world.ask(token).status_code for _ in range(3)] == [200, 200, 403]
    assert world.view()["capped"] and world.view()["refused"] == {"budget": 1}
    world.admin.put("/sessions/s1", json={"models": {SONNET: RATES}, "budget_usd": 1, "max_parallel": 2})
    assert world.ask(token).status_code == 200  # the token still works, the spend was kept
    assert world.view()["spent_usd"] == 0.036


def test_a_restart_keeps_the_spend_and_the_token(world):
    token = world.session(budget_usd=0.02)
    world.ask(token), world.ask(token)
    with open(world.path / "s1" / "usage.jsonl", "a") as f:
        f.write('{"at": 1, "mod')  # killed while writing
    world.start()
    assert world.view()["spent_usd"] == 0.024 and world.ask(token).status_code == 403


def test_a_new_token_replaces_the_old_one_and_a_revoked_one_is_dead(world):
    old, other = world.session(), world.session("s2")
    new = world.admin.post("/sessions/s1/token").json()["token"]
    assert world.ask(old).status_code == 401 and world.ask(new).status_code == 200
    assert world.admin.delete("/sessions/s1/token").status_code == 204
    assert world.ask(new).status_code == 401 and world.ask(other).status_code == 200
    assert world.view()["requests"] == 1 and world.view("s2")["requests"] == 1


def test_a_long_prompt_uses_the_long_rates(world):
    long = {**{k: v * 5 for k, v in RATES.items() if v}, "above": 100_000}
    token = world.session(models={SONNET: {**RATES, "long": long}})
    world.up.usage = {"input_tokens": 1, "cache_read_input_tokens": 100_000, "output_tokens": 0}
    world.ask(token)
    assert world.view()["spent_usd"] == pytest.approx((1 * 10 + 100_000 * 0.5) / 1e6)


def test_errors_of_the_api_pass_through_and_cost_nothing(world):
    token = world.session()
    world.up.status, world.up.usage = 529, {}
    assert world.ask(token).status_code == 529
    world.up.error = httpx.ConnectError("no")
    assert world.ask(token).status_code == 502
    view = world.view()
    assert view["spent_usd"] == 0 and view["active"] == 0


def test_the_checked_body_is_what_is_sent(world):
    raw = '{"model": "claude-fable-5-2", "model": "%s", "messages": [{"role": "user", "content": "half \\ud83d 中"}]}' % SONNET
    reply = TestClient(world.app).post("/v1/messages", content=raw.encode(), headers={"x-api-key": world.session()})
    sent = world.up.seen[0].content
    assert reply.status_code == 200 and b"fable" not in sent and json.loads(sent)["messages"][0]["content"] == "half \ud83d 中"


async def _asgi(world, token):
    return httpx.AsyncClient(transport=httpx.ASGITransport(world.app), base_url="http://gateway", headers={"x-api-key": token})


@pytest.mark.parametrize("how", ["parallel", "gone"])
def test_requests_that_run(world, how):
    token = world.session(max_parallel=2)
    body = {"model": SONNET, "stream": True, "max_tokens": 5, "messages": []}

    async def run():
        world.up.hold = asyncio.Event()
        async with await _asgi(world, token) as client:
            tasks = [asyncio.create_task(client.post("/v1/messages", json=body)) for _ in range(2)]
            while world.ledger.sessions["s1"].active < 2:
                await asyncio.sleep(0.01)
            if how == "parallel":
                refused = await client.post("/v1/messages", json=body)
                assert refused.status_code == 429 and refused.headers["retry-after"] == "2"
                world.up.hold.set()
                assert [r.status_code for r in await asyncio.gather(*tasks)] == [200, 200]
            else:  # the session is stopped: the token first, then the container
                world.ledger.revoke(world.ledger.sessions["s1"])
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                world.up.hold.set()
            for _ in range(200):
                if not world.ledger.sessions["s1"].active:
                    break
                await asyncio.sleep(0.01)

    asyncio.run(run())
    assert world.view()["active"] == 0 and world.view()["spent_usd"] == 0.024


def test_neither_key_nor_token_nor_text_is_written(world, caplog):
    caplog.set_level(logging.DEBUG)
    token = world.session()
    world.ask(token), world.ask(token, speed="fast")
    written = "".join(p.read_text() for p in world.path.rglob("*") if p.is_file()) + "\n".join(
        r.getMessage() for r in caplog.records if r.name == "gateway")
    for secret in (KEY, token, "SECRET-TEXT"):
        assert secret not in written


def test_a_body_that_is_all_brackets_or_deep_is_refused(world):
    token = world.session()
    for raw in (b'{"messages": [' + b"{}," * 600_000 + b"{}]}", b'{"messages": ' + b"[" * 100_000 + b"]" * 100_000 + b"}", b"{"):
        reply = TestClient(world.app).post("/v1/messages", content=raw, headers={"x-api-key": token})
        assert reply.status_code == 403
    assert world.view()["active"] == 0 and not world.up.seen


def test_a_place_is_taken_before_the_body_is_read(world):
    """Bodies that never end can wait in memory only as often as the session may ask at once."""

    token = world.session(max_parallel=2)

    async def run():
        go_on = asyncio.Event()

        async def endless():
            yield b"{"
            await go_on.wait()

        async with await _asgi(world, token) as client:
            waiting = [asyncio.create_task(client.post("/v1/messages", content=endless())) for _ in range(2)]
            while world.ledger.sessions["s1"].active < 2:
                await asyncio.sleep(0.01)
            assert (await client.post("/v1/messages", json={})).status_code == 429
            go_on.set()
            assert [r.status_code for r in await asyncio.gather(*waiting)] == [403, 403]

    asyncio.run(run())
    assert world.view()["active"] == 0


def test_the_admin_port_reads_no_body_without_the_secret_and_no_large_one(world):
    async def ask(headers):
        read = 0

        async def body():
            nonlocal read
            for _ in range(100):
                read += 1
                yield b"x" * 65536

        async with httpx.AsyncClient(transport=httpx.ASGITransport(world.admin.app), base_url="http://g") as client:
            return (await client.put("/sessions/x", content=body(), headers=headers)).status_code, read

    assert asyncio.run(ask({})) == (401, 0)
    assert asyncio.run(ask(AUTH)) == (413, 0)  # no length given
    assert asyncio.run(ask({**AUTH, "content-length": "6553600"})) == (413, 0)


def test_refusals_do_not_fill_the_log(world, caplog):
    token = world.session()
    for _ in range(50):
        world.ask(token, speed="fast")
    assert world.view()["refused"] == {"rule": 50}
    assert sum(r.name == "gateway" for r in caplog.records) == 5


def test_the_content_type_of_the_session_is_not_passed_on(world):
    world.ask(world.session(), headers={"content-type": "application/json; charset=utf-7"})
    assert world.up.seen[0].headers["content-type"] == "application/json"


def test_the_admin_side(world):
    world.session()
    assert TestClient(world.admin.app).get("/health").status_code == 401
    assert world.admin.get("/health").json() == {"status": "ok", "has_key": True, "sessions": 1}
    assert world.admin.put("/sessions/..%2Fx", json={"models": {SONNET: RATES}, "budget_usd": 1, "max_parallel": 1}).status_code in (404, 422)
    assert world.admin.put("/sessions/.x", json={"models": {SONNET: RATES}, "budget_usd": 1, "max_parallel": 1}).status_code == 422
    assert world.admin.delete("/sessions/s1").status_code == 204
    assert world.admin.get("/sessions").json() == [] and not (world.path / "s1").exists()


def test_the_view_splits_the_cost_by_model(world):
    token = world.session()
    world.ask(token)
    view = world.view()
    [(model, used)] = view["by_model"].items()
    assert model in view["agents"][""]["models"] and used["cost"] == pytest.approx(view["spent_usd"], abs=1e-6)
    lead = view["agents"][""]
    assert used["input"] == sum(lead[c] for c in ("input", "cache_read", "cache_write_5m", "cache_write_1h")) and used["output"] == lead["output"]
