"""The real session's side of the runner and the gateway: restarts, limits, hostile files (AC7)."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile

import httpx
import pytest
from tests.pipeline_harness import make_project, make_task

from core.execution.runner_client import ExecResult, FakeRunner, RunnerUnavailable
from core.execution.settings import ExecutionSettings
from core.execution.workspace import WorkspaceError, collect_project_files
from core.session import export, remote
from core.session.export import read_export
from core.session.space import SpaceError, TurnSpec, Use
from core.stores import SessionRecord
from models.session_line import DEFAULTS

SETTINGS = ExecutionSettings(enabled=True, image="img", commands=[{"argv": ["run", "tests"]}], exclude=["target"])


def tar(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        for name, content in entries.items():
            info = tarfile.TarInfo(name)
            if isinstance(content, bytes):
                info.size = len(content)
                t.addfile(info, io.BytesIO(content))
            else:
                info.type, info.linkname = content
                t.addfile(info)
    return out.getvalue()


# -- the files -------------------------------------------------------------------------------------
def test_only_plain_project_files_come_back():
    found = read_export(io.BytesIO(tar({
        "src": (tarfile.DIRTYPE, ""), "src/a.py": b"a", "src/深/b.py": b"b", "src/tasks.yaml": b"x", "src/TODO.md": b"x",
        "src/Execution.YAML": b"x", "src/agents": (tarfile.DIRTYPE, ""), "src/agents/x.yaml": b"x", "src/Logs/x": b"x",
        "src/.git/hooks/pre-commit": b"x", "src/sub/.GIT/config": b"x", "src/.env": b"x", "src/.ENV.local": b"x",
        "src/node_modules/m/i.js": b"x", "src/target/big": b"x", "src/link": (tarfile.SYMTYPE, "/etc/passwd"),
        "src/hard": (tarfile.LNKTYPE, "src/a.py"), "src/pipe": (tarfile.FIFOTYPE, ""), "src/dev": (tarfile.CHRTYPE, ""),
        "src/sub/agents/ok.py": b"c", "src/sub/tasks.yaml": b"d", "src/new\nline": b"x", "src/back\\slash": b"x",
    })), ["target"])
    assert found.files == {"a.py": b"a", "深/b.py": b"b", "sub/agents/ok.py": b"c", "sub/tasks.yaml": b"d"}
    assert set(found.skipped) == {
        "tasks.yaml", "TODO.md", "Execution.YAML", "agents", "Logs", ".git", "sub/.GIT", ".env", ".ENV.local", "node_modules",
        "target", "link", "hard", "pipe", "dev", "new?line", "back\\slash"}


@pytest.mark.parametrize("entries", [{"etc/x": b"x"}, {"/src/x": b"x"}, {"src/../x": b"x"}, {"src//x": b"x"}])
def test_paths_that_lead_out_are_never_taken(entries):
    try:
        found = read_export(io.BytesIO(tar(entries)))
    except WorkspaceError:
        return
    assert all(p == "x" and "src//x" in entries for p in found.files)


def test_a_broken_or_huge_export_is_an_error(monkeypatch):
    whole = tar({"src/a": b"a" * 5000})
    for data in (whole[:3000], b"no tar at all" * 100):
        with pytest.raises(WorkspaceError):
            read_export(io.BytesIO(data))
    monkeypatch.setattr(export, "MAX_PROJECT_BYTES", 4000)
    with pytest.raises(WorkspaceError, match="exclude"):
        read_export(io.BytesIO(whole))


# -- the services ----------------------------------------------------------------------------------
class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks, broken=False):
        self.chunks, self.broken = chunks, broken

    async def __aiter__(self):
        for c in self.chunks:
            yield c
        if self.broken:
            raise httpx.ReadError("gone")


class World:
    """Answers per ``"METHOD path"``: a list is used up one by one, its last answer stays."""

    def __init__(self, tmp_path, monkeypatch, execution=SETTINGS, sandbox=None, **answers):
        monkeypatch.setattr(remote, "RETRY_S", 0.001)
        self.task = make_task()
        self.project = make_project(tmp_path, [self.task])
        self.seen, self.sandbox = [], sandbox or FakeRunner(step_delay_ms=0)
        self.record = SessionRecord("ab" * 16, "demo", self.task.id, "main", "working", 2.0,
                                    settings={**DEFAULTS, "model": "claude-sonnet-5-6"})
        self.answers = {
            "GET gateway": {"spent_usd": 0.5, "active": 0, "by_model": {}, "agents": {}}, "PUT gateway": {}, "POST gateway/token": {"token": "ala-t"}, "DELETE gateway/token": 204,
            "DELETE gateway": 204, "PUT runner": 201, "DELETE runner": 204, "POST runner/turns/1": 201, "POST runner/turns/2": 201,
            "GET runner/turns/1": {"state": "exited", "exit_code": 0, "timed_out": False, "out_of_memory": False, "stderr": ""}, **answers}
        secret = tmp_path / "secret"
        secret.write_text("s3cret\n")
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        self.space = remote.RemoteSession(
            self.task, self.record, self.project, runner=remote.Service("runner", "http://runner", str(secret), client),
            gateway=remote.Service("gateway", "http://gateway", str(secret), client), sandbox=self.sandbox, execution=execution)

    async def answer(self, request):
        path = request.url.path.replace("/v1", "").replace(f"/sessions/{self.record.id}", "")
        key = f"{request.method} {request.url.host}{path}"
        assert request.headers["authorization"] == "Bearer s3cret"
        self.seen.append((key, request))
        given = self.answers[key]
        if isinstance(given, list):
            given = given.pop(0) if len(given) > 1 else given[0]
        if isinstance(given, Exception):
            raise given
        if isinstance(given, httpx.Response):
            return given
        return httpx.Response(given, json={"detail": "why"}) if isinstance(given, int) and given != 204 else httpx.Response(
            204 if given == 204 else 200, **({} if given == 204 else {"json": given}))

    @property
    def keys(self):
        return [k for k, _ in self.seen]

    def body(self, key):
        return json.loads(next(r for k, r in self.seen if k == key).content)


async def checked(w):
    return await w.space.check(1, (await w.space.result({})).files)


def test_opening_hands_over_the_project_and_the_limits(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    (w.project / ".env").write_text("SECRET=1")
    asyncio.run(w.space.open(collect_project_files(w.project)))
    limits = w.body("PUT gateway")
    assert (limits["budget_usd"], limits["max_parallel"]) == (2.0, 5) and "claude-haiku-5-5" in limits["models"]
    assert b"SECRET=1" not in next(r for k, r in w.seen if k == "PUT runner").content


def test_a_turn_gets_what_is_left_and_a_new_token(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    asyncio.run(w.space.start(2, TurnSpec("p", "s", 77)))
    turn = w.body("POST runner/turns/2")
    assert (turn["budget_usd"], turn["timeout_s"], turn["resume"], turn["token"]) == (pytest.approx(1.35), 77, True, "ala-t")
    assert turn["claude_session"].replace("-", "") == w.record.id


def test_a_turn_whose_answer_was_lost_is_not_an_error(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"POST runner/turns/1": [httpx.ReadError("x"), 409]})
    asyncio.run(w.space.start(1, TurnSpec("p", "s", 60)))
    (tmp_path / "b").mkdir()
    w = World(tmp_path / "b", monkeypatch, **{"POST runner/turns/1": 409, "GET runner/turns/1": 404})
    with pytest.raises(SpaceError):
        asyncio.run(w.space.start(1, TurnSpec("p", "s", 60)))


def test_the_output_goes_on_where_it_broke_off(tmp_path, monkeypatch):
    running = {"state": "running", "deadline": 1}
    ended = {"state": "exited", "exit_code": 0, "timed_out": False, "out_of_memory": False, "stderr": ""}
    w = World(tmp_path, monkeypatch, **{
        "GET runner/turns/1/output": [httpx.Response(200, stream=Stream([b"abc", b"de"], broken=True)), httpx.ConnectError("x"),
                                      httpx.Response(200, stream=Stream([b"fg"]))],
        "GET runner/turns/1": [running, httpx.ConnectError("x"), 503, ended]})

    async def read():
        return [c async for c in w.space.output(1, 0)]

    assert b"".join(asyncio.run(read())) == b"abcdefg"
    assert [r.url.params["offset"] for k, r in w.seen if k.endswith("/output")] == ["0", "5", "5"]


def test_a_container_that_is_gone_ends_the_reading(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"GET runner/turns/1/output": 404, "GET runner/turns/1": 404})

    async def read():
        return [c async for c in w.space.output(1, 0)]

    with pytest.raises(SpaceError, match="不見"):
        asyncio.run(read())


def test_a_service_that_stays_away_is_an_error_after_a_while(tmp_path, monkeypatch):
    monkeypatch.setattr(remote.Service.ask, "__kwdefaults__", {**remote.Service.ask.__kwdefaults__, "patience": 0.01})
    w = World(tmp_path, monkeypatch, **{"GET gateway": httpx.ConnectError("x")})
    with pytest.raises(SpaceError, match="gateway 無法使用"):
        asyncio.run(w.space.account())
    assert len(w.seen) > 1


def test_the_system_tests_what_the_session_left_with_its_own_rules(tmp_path, monkeypatch):
    left = tar({"src/new.py": b"new", "src/tasks.yaml": b"mine", "src/target/x": b"x"})
    fails = FakeRunner(step_delay_ms=0, script=lambda argv: ExecResult(1, "boom at line 3"))
    w = World(tmp_path, monkeypatch, sandbox=fails, **{"GET runner/files": httpx.Response(200, content=left)})
    check = asyncio.run(checked(w))
    assert check.passed is False and "boom at line 3" in check.feedback and check.commands[0]["exit_code"] == 1
    with tarfile.open(fileobj=io.BytesIO(fails.created[0]["tar"])) as t:
        files = {m.name: t.extractfile(m).read() for m in t if m.isfile()}
    assert files == {"new.py": b"new", "tasks.yaml": (w.project / "tasks.yaml").read_bytes()}
    assert not fails.live


def test_a_project_without_commands_is_not_tested(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, execution=ExecutionSettings())
    assert asyncio.run(w.space.check(1, {})).passed is None and w.seen == [] and w.space.commands == []


def test_a_sandbox_that_can_not_run_is_our_error(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"GET runner/files": httpx.Response(200, content=tar({"src/a": b"a"}))})
    w.space._sandbox = None
    with pytest.raises(SpaceError, match="系統測試無法執行"):
        asyncio.run(checked(w))


def test_a_runner_that_goes_away_during_the_test_is_asked_again(tmp_path, monkeypatch):
    class Restarts(FakeRunner):
        times = 1

        def exec(self, *args, **kwargs):
            if self.times:
                self.times -= 1
                raise RunnerUnavailable("gone")
            return super().exec(*args, **kwargs)

    def world(name):
        (tmp_path / name).mkdir()
        return World(tmp_path / name, monkeypatch, sandbox=Restarts(step_delay_ms=0), **{
            "GET runner/files": httpx.Response(200, content=tar({"src/a": b"a"})), "GET runner/health": {"docker": True}})

    w = world("once")
    assert asyncio.run(checked(w)).passed is True and w.keys.count("GET runner/health") == 1
    w = world("always")
    w.sandbox.times = 99
    with pytest.raises(SpaceError, match="gone"):
        asyncio.run(checked(w))
    assert w.keys.count("GET runner/health") == remote.TRIES - 1


def test_files_that_break_off_are_read_again(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{
        "GET runner/files": [httpx.ReadError("gone"), httpx.Response(200, content=tar({"src/a": b"a"}))], "GET runner/health": {}})
    assert asyncio.run(w.space.result({})).files == {"a": b"a"} and w.keys.count("GET runner/files") == 2


def test_a_stop_does_not_wait_for_a_gateway_that_is_away(tmp_path, monkeypatch):
    monkeypatch.setattr(remote, "STOP_PATIENCE_S", 0)
    w = World(tmp_path, monkeypatch, **{"DELETE gateway/token": 503, "POST runner/stop": 204})
    asyncio.run(w.space.halt())
    assert w.keys[-1] == "POST runner/stop"


def test_once_stopped_nothing_waits_for_a_gateway_that_is_away(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"GET gateway": 503})

    async def go():
        asking = asyncio.create_task(w.space.account())
        while w.keys.count("GET gateway") < 2:
            await asyncio.sleep(0.001)
        w.space._halted = True
        async with asyncio.timeout(1):
            with pytest.raises(SpaceError):
                await asking

    asyncio.run(go())


def test_closing_revokes_the_token_first_and_goes_on_after_a_failure(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"DELETE runner": 500})
    asyncio.run(w.space.close())
    assert w.keys == ["DELETE gateway/token", "DELETE runner", "DELETE gateway"]


def test_the_account_as_the_gateway_tells_it(tmp_path, monkeypatch):
    counts = {"input": 1, "cache_read": 20, "cache_write_5m": 300, "cache_write_1h": 4000, "output": 7}
    w = World(tmp_path, monkeypatch, **{"GET gateway": {
        "spent_usd": 0.4, "active": 2, "by_model": {"claude-haiku-5-5": {"cost": 0.4, "input": 4321, "output": 7}},
        "agents": {"": {**counts, "cost": 0.4, "requests": 1, "models": {}}}}})
    account = asyncio.run(w.space.account())
    assert (account.cost_usd, account.active) == (0.4, 2)
    assert account.models == {"claude-haiku-5-5": Use(4321, 7, 0.4)} and account.agents == {"": Use(4321, 7, 0.4)}


def test_a_stop_ends_the_wait_for_a_place_and_takes_the_token_first(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"POST runner/turns/1": 503, "POST runner/stop": 204})

    async def go():
        waiting = asyncio.create_task(w.space.start(1, TurnSpec("p", "s", 60)))
        while w.keys.count("POST runner/turns/1") < 3:
            await asyncio.sleep(0.001)
        await w.space.halt()
        async with asyncio.timeout(1):
            with pytest.raises(SpaceError):
                await waiting

    asyncio.run(go())
    assert w.keys.index("DELETE gateway/token") < w.keys.index("POST runner/stop")


def test_a_turn_that_started_during_the_stop_is_stopped_too(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, **{"POST runner/stop": 204})
    w.space._halted = True
    asyncio.run(w.space.start(1, TurnSpec("p", "s", 60)))
    assert w.keys[-2:] == ["DELETE gateway/token", "POST runner/stop"]
