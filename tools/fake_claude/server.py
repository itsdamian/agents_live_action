"""A stand-in for the Claude API, so the real Claude Code CLI runs in tests without a key, network or cost.

The answers are scripted by the prompt itself: the newest user text holding ``FAKE{"steps": [...]}`` says
what the model does, one step per request. A subagent's prompt carries its own script. A step may have
``text``, ``tools`` (``[{"name", "input"}]``), ``delay_s`` (before the answer), ``usage`` (merged over
small defaults) and ``status`` (an HTTP error instead of an answer). After the last step: "done".

    python server.py [port] [request-log.jsonl]      # standard library only
"""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARK = "FAKE{"
USAGE = {"input_tokens": 10, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 20}


def script_of(text: str) -> list[dict] | None:
    at = text.find(MARK)
    if at < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(text, at + len(MARK) - 1)[0].get("steps")
    except ValueError:
        return None


def step_for(messages: list[dict]) -> dict:
    """The step of the newest script: its number is how often the model has answered since."""

    answers = 0
    for message in reversed(messages):
        if message["role"] == "assistant":
            answers += 1
            continue
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            steps = script_of(block.get("text", "")) if block.get("type") == "text" else None
            if steps is not None:
                return steps[answers] if answers < len(steps) else {"text": "done"}
    return {"text": "done"}


def answer(model: str, step: dict) -> dict:
    content: list[dict] = []
    if step.get("text"):
        content.append({"type": "text", "text": step["text"]})
    for tool in step.get("tools", ()):
        content.append({"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:24]}", "name": tool["name"], "input": tool["input"]})
    return {
        "id": f"msg_{uuid.uuid4().hex[:24]}", "type": "message", "role": "assistant", "model": model, "content": content,
        "stop_reason": "tool_use" if step.get("tools") else "end_turn", "stop_sequence": None,
        "usage": {**USAGE, **step.get("usage", {})},
    }


def sse(message: dict):
    """The message as the API streams it."""

    def event(kind: str, **data) -> bytes:
        return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode()

    usage = message["usage"]
    yield event("message_start", message={**message, "content": [], "stop_reason": None, "usage": {**usage, "output_tokens": 1}})
    for i, block in enumerate(message["content"]):
        if block["type"] == "text":
            yield event("content_block_start", index=i, content_block={"type": "text", "text": ""})
            yield event("content_block_delta", index=i, delta={"type": "text_delta", "text": block["text"]})
        else:
            yield event("content_block_start", index=i, content_block={**block, "input": {}})
            yield event("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": json.dumps(block["input"])})
        yield event("content_block_stop", index=i)
    yield event("message_delta", delta={"stop_reason": message["stop_reason"], "stop_sequence": None}, usage=usage)
    yield event("message_stop")


class Handler(BaseHTTPRequestHandler):
    log_path: str | None = None
    lock = threading.Lock()

    def log_message(self, *args) -> None: ...

    def _json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._json(200, {"status": "ok"})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if self.path.split("?")[0].endswith("/count_tokens"):
            return self._json(200, {"input_tokens": 10})
        step = step_for(body.get("messages", []))
        if self.log_path:
            entry = {"at": time.time(), "model": body.get("model"), "key": self.headers.get("x-api-key"),
                     "session": self.headers.get("x-claude-code-session-id"),
                     "agent": self.headers.get("x-claude-code-agent-id"), "step": step,
                     # What the pinned CLI sends: the gateway only lets known fields through.
                     "path": self.path, "fields": sorted(body), "max_tokens": body.get("max_tokens"),
                     "message_keys": sorted({k for m in body.get("messages", []) for k in m}),
                     "block_types": sorted({b.get("type", "?") for m in body.get("messages", []) if isinstance(m["content"], list)
                                            for b in m["content"]}),
                     "system_types": sorted({b.get("type", "?") for b in body.get("system", []) if isinstance(b, dict)}),
                     "tool_types": sorted({t.get("type", "") for t in body.get("tools") or []}),
                     "betas": self.headers.get("anthropic-beta"), "headers": sorted(k.lower() for k in self.headers)}
            with self.lock, open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        time.sleep(step.get("delay_s", 0))
        if step.get("status"):
            return self._json(step["status"], {"type": "error", "error": {"type": "api_error", "message": step.get("text", "scripted error")}})
        message = answer(body.get("model", "?"), step)
        if not body.get("stream"):
            return self._json(200, message)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        try:
            for chunk in sse(message):
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # the client was stopped


def serve(port: int = 0, log_path: str | None = None, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """A server ready for ``serve_forever``; port 0 picks a free one (``server.server_port``)."""

    return ThreadingHTTPServer((host, port), type("BoundHandler", (Handler,), {"log_path": log_path}))


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8080, sys.argv[2] if len(sys.argv) > 2 else None).serve_forever()
