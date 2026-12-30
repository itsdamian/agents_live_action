"""The gateway (specs/claude-session-lines, plan S3): the only way from a session to Claude.

It alone holds the API key for sessions. Two ports: sessions reach ``session_app`` (their network has
nothing else), the backend reaches ``admin_app`` with a shared secret. Request and answer text is never logged.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
from pathlib import Path

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ledger import SESSION_ID, Ledger, Session
from rules import Refused, betas, check

log = logging.getLogger("gateway")

MAX_BODY = 32 * 1024 * 1024
PASS_UP = re.compile(r"accept|content-type|user-agent|anthropic-version|x-app|x-stainless-[a-z-]+")
PASS_DOWN = re.compile(r"content-type|request-id|retry-after|x-should-retry|anthropic-ratelimit-[a-z-]+")
AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Rates(BaseModel):
    """Dollars per million tokens."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write_5m: float = Field(ge=0)
    cache_write_1h: float = Field(ge=0)


class LongRates(Rates):
    above: int = Field(gt=0)


class ModelRates(Rates):
    long: LongRates | None = None


class Limits(BaseModel):
    models: dict[str, ModelRates] = Field(min_length=1)
    budget_usd: float = Field(ge=0)
    max_parallel: int = Field(ge=1, le=64)
    max_output_tokens: int = Field(default=32_000, ge=1)


def load_or_create_secret(path: str | os.PathLike[str]) -> str:
    """The secret the backend shares; made on first start on a volume the backend mounts read-only."""

    p = Path(path)
    if p.exists() and (secret := p.read_text().strip()):
        return secret
    p.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(32)
    with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(secret + "\n")
    return secret


def _error(status: int, kind: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}}, status, headers)


class _Usage:
    """Reads the usage out of an answer while it passes by."""

    def __init__(self, stream: bool) -> None:
        self.stream, self.usage, self._rest = stream, {}, b""

    def feed(self, chunk: bytes) -> None:
        self._rest += chunk
        if self.stream:
            *lines, self._rest = self._rest.split(b"\n")
            for line in lines:
                if line.startswith(b"data:") and b'"usage"' in line:
                    self._take(line[5:])

    def end(self) -> dict:
        if not self.stream:
            self._take(self._rest)
        return self.usage

    def _take(self, data: bytes) -> None:
        try:
            event = json.loads(data)
        except ValueError:
            return
        if isinstance(event, dict):
            usage = event.get("usage") or (event.get("message") or {}).get("usage") or {}
            self.usage.update({k: v for k, v in usage.items() if v is not None})


def create_session_app(ledger: Ledger, api_key: str, upstream: str, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    client = httpx.AsyncClient(base_url=upstream, timeout=httpx.Timeout(600, connect=15), transport=transport, trust_env=False)
    running: set[asyncio.Task] = set()

    def refuse(session: Session, reason: str, status: int, kind: str, message: str, headers: dict | None = None) -> JSONResponse:
        session.refused[reason] = session.refused.get(reason, 0) + 1
        log.warning("session %s refused: %r", session.id, message if reason == "rule" else reason)
        return _error(status, kind, message, headers)

    @app.post("/v1/messages")
    @app.post("/v1/messages/count_tokens")
    async def messages(request: Request):
        given = request.headers.get("x-api-key") or request.headers.get("authorization", "").removeprefix("Bearer ")
        session = ledger.by_token(given)
        if session is None:
            return _error(401, "authentication_error", "unknown or revoked token")
        raw = bytearray()
        async for part in request.stream():
            raw += part
            if len(raw) > MAX_BODY:
                return refuse(session, "size", 413, "request_too_large", "request too large")
        try:
            body = check(json.loads(raw), set(session.models))
        except (Refused, ValueError, RecursionError) as e:
            return refuse(session, "rule", 403, "permission_error", str(e) if isinstance(e, Refused) else "invalid JSON")
        # From here to ``active += 1`` nothing waits, so no other request can come in between.
        if ledger.by_token(given) is not session:
            return _error(401, "authentication_error", "unknown or revoked token")
        if session.spent_usd >= session.budget_usd:
            return refuse(session, "budget", 403, "permission_error", "the budget of this task is used up")
        if session.active >= session.max_parallel:
            return refuse(session, "parallel", 429, "rate_limit_error", "too many requests at once", {"retry-after": "2"})
        if "max_tokens" in body:
            body["max_tokens"] = min(body["max_tokens"], session.max_output_tokens)
        headers = {k: v for k, v in request.headers.items() if PASS_UP.fullmatch(k)}
        headers["x-api-key"] = api_key
        if known := betas(request.headers.get("anthropic-beta")):
            headers["anthropic-beta"] = known
        agent = request.headers.get("x-claude-code-agent-id")
        agent = agent if agent and AGENT_ID.fullmatch(agent) else None

        # Written again from what was checked, never the raw bytes: with a doubled key, Claude's API could
        # read another value than the check did. ASCII escapes keep half an emoji sendable.
        content = json.dumps(body, separators=(",", ":")).encode()

        # The answer is read to its end by its own task: when the session is stopped, the request is
        # billed all the same, and its usage must still be counted.
        started: asyncio.Future[httpx.Response] = asyncio.get_running_loop().create_future()
        chunks: asyncio.Queue[bytes | None] = asyncio.Queue()

        async def forward() -> None:
            usage = _Usage(bool(body.get("stream")))
            status, ended = 0, False
            try:
                path = request.url.path + ("?beta=true" if request.query_params.get("beta") == "true" else "")
                async with client.stream("POST", path, content=content, headers=headers) as reply:
                    status = reply.status_code
                    started.set_result(reply)
                    async for chunk in reply.aiter_bytes():
                        usage.feed(chunk)
                        chunks.put_nowait(chunk)
                ended = True
            except Exception as e:  # noqa: BLE001 - the session must get an answer whatever went wrong
                log.warning("session %s: Claude's API: %s", session.id, type(e).__name__)
                if not started.done():
                    started.set_exception(e)
            finally:
                session.active -= 1
                if counted := usage.end():
                    if "input_tokens" in counted and not request.url.path.endswith("/count_tokens"):
                        ledger.record(session, body["model"], agent, counted, status=status, **({} if ended else {"cut": True}))
                chunks.put_nowait(None)

        session.active += 1
        task = asyncio.create_task(forward())
        running.add(task)
        task.add_done_callback(running.discard)
        try:
            reply = await asyncio.shield(started)
        except Exception:  # noqa: BLE001
            return _error(502, "api_error", "Claude's API could not be reached")

        async def relay():
            while (chunk := await chunks.get()) is not None:
                yield chunk

        return StreamingResponse(relay(), reply.status_code, {k: v for k, v in reply.headers.items() if PASS_DOWN.fullmatch(k)})

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def anything_else(path: str):
        return _error(403, "permission_error", "only POST /v1/messages is allowed")

    return app


def create_admin_app(ledger: Ledger, secret: str, has_key: bool) -> FastAPI:
    def auth(authorization: str = Header(default="")) -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
            raise HTTPException(401, "invalid or missing secret")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(auth)])

    def find(id: str) -> Session:
        if (session := ledger.sessions.get(id)) is None:
            raise HTTPException(404, "no such session")
        return session

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "has_key": has_key, "sessions": len(ledger.sessions)}

    @app.get("/sessions")
    async def sessions() -> list[str]:
        return sorted(ledger.sessions)

    @app.put("/sessions/{id}")
    async def put(id: str, limits: Limits) -> dict:
        if not SESSION_ID.fullmatch(id):
            raise HTTPException(422, "invalid session id")
        return ledger.put(id, **limits.model_dump()).view()

    @app.get("/sessions/{id}")
    async def get(id: str) -> dict:
        return find(id).view()

    @app.post("/sessions/{id}/token")
    async def issue(id: str) -> dict:
        """A token for the next turn. The one before stops working."""
        return {"token": ledger.issue(find(id))}

    @app.delete("/sessions/{id}/token", status_code=204)
    async def revoke(id: str) -> None:
        """No new request from now on; those already sent run to their end and are counted."""
        ledger.revoke(find(id))

    @app.delete("/sessions/{id}", status_code=204)
    async def delete(id: str) -> None:
        ledger.delete(find(id))

    return app


async def _serve() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip().strip("'\"")
    ledger = Ledger(os.environ.get("GATEWAY_DATA", "/data"))
    secret = load_or_create_secret(os.environ.get("GATEWAY_SECRET_FILE", "/run/gateway-secret/token"))
    upstream = os.environ.get("GATEWAY_UPSTREAM", "https://api.anthropic.com")
    apps = (
        (create_session_app(ledger, key, upstream), int(os.environ.get("GATEWAY_SESSION_PORT", "8080"))),
        (create_admin_app(ledger, secret, bool(key)), int(os.environ.get("GATEWAY_ADMIN_PORT", "8081"))),
    )
    servers = [uvicorn.Server(uvicorn.Config(a, host="0.0.0.0", port=p, access_log=False, log_level="warning")) for a, p in apps]
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(_serve())
