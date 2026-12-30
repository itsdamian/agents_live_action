"""What a session may ask of Claude (plan S3). Only known fields pass, so a new API feature stays closed
until somebody looks at it. The lists hold what the pinned Claude Code CLI sends (``tools/fake_claude``
records it); check them again when the CLI version changes.
"""

from __future__ import annotations

import json

FIELDS = {
    "context_management", "max_tokens", "messages", "metadata", "model", "output_config", "stream", "system",
    "thinking", "tools", "tool_choice", "stop_sequences", "temperature",
}
BETAS = {
    "claude-code-20250219", "interleaved-thinking-2025-05-14", "context-management-2025-06-27",
    "per-turn-control-2026-07-01", "mid-conversation-tool-changes-2026-07-01", "thinking-token-count-2026-05-13",
    "advanced-tool-use-2025-11-20", "effort-2025-11-24", "thinking-display-updates-2026-08-18",
}
MESSAGE_KEYS = {"role", "content", "output_config", "clear_at"}
# Blocks without anything that Claude's servers would run or fetch. Results of server tools, uploads into a
# container and whatever comes later are not here.
BLOCKS = {"text", "image", "document", "tool_use", "tool_result", "thinking", "redacted_thinking", "tool_reference",
          "tool_addition", "tool_removal"}
# A source of another type makes Claude's servers fetch something (``url``) or read the account's files.
SOURCES = {"base64", "text", "content"}
# Parsed JSON takes many times its size when it is all brackets; no real request comes near this.
MAX_CONTAINERS = 500_000


class Refused(Exception):
    """The request may not be sent; the message goes back to the session."""


def _no(what: str, value: object) -> Refused:
    return Refused(f"{what} not allowed: {str(value)[:60]}")


def _check_tool(tool: object) -> None:
    # A tool with a type of its own runs on Claude's servers (web search, code execution, ...): a way out
    # of the closed network. The tools of the CLI have no type and run in the container.
    if not isinstance(tool, dict) or tool.get("type", "custom") != "custom":
        raise _no("tool type", tool.get("type") if isinstance(tool, dict) else tool)


def _check_content(content: object) -> None:
    """Text, or a list of known blocks. Anything of another shape is refused, not skipped."""

    if content is None or isinstance(content, str):
        return
    if not isinstance(content, list):
        raise _no("content", type(content).__name__)
    for block in content:
        if not isinstance(block, dict):
            raise _no("block", type(block).__name__)
        kind = block.get("type")
        if not isinstance(kind, str) or kind not in BLOCKS:
            raise _no("block type", kind)
        if kind == "tool_use":
            continue  # its input is data of a tool that runs in the container
        if wrong := {"file_id", "tools", "url"} & block.keys():
            raise _no("block field", sorted(wrong)[0])
        if kind in ("tool_addition", "tool_removal"):
            tool = block.get("tool")
            if not isinstance(tool, dict) or tool.get("type") != "tool_reference":
                raise _no("tool type", tool.get("type") if isinstance(tool, dict) else tool)
        if "source" in block:
            source = block["source"]
            if not isinstance(source, dict) or not isinstance(source.get("type"), str) or source["type"] not in SOURCES:
                raise _no("source type", source.get("type") if isinstance(source, dict) else source)
            _check_content(source.get("content"))
        _check_content(block.get("content"))


def _list(body: dict, field: str) -> list:
    value = body.get(field)
    if value is None:
        return []
    if not isinstance(value, list):
        raise _no(field, type(value).__name__)
    return value


def parse(raw: bytes) -> object:
    if raw.count(b"{") + raw.count(b"[") > MAX_CONTAINERS:
        raise Refused("too many objects in the request")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise Refused("invalid JSON") from e


def check(body: object, models: set[str]) -> dict:
    """The request body when it is allowed; raises :class:`Refused`."""

    if not isinstance(body, dict):
        raise Refused("the body must be a JSON object")
    if unknown := sorted(set(body) - FIELDS):
        raise Refused(f"fields not allowed: {', '.join(unknown)[:200]}")
    model = body.get("model")
    if not isinstance(model, str) or model not in models:
        raise _no("model", model)
    if type(body.get("max_tokens", 0)) is not int:  # a float would slip past the limit
        raise Refused("max_tokens must be an integer")
    for tool in _list(body, "tools"):
        _check_tool(tool)
    try:
        _check_content(body.get("system"))
        for message in _list(body, "messages"):
            if not isinstance(message, dict) or (set(message) - MESSAGE_KEYS):
                raise _no("message", sorted(set(message) - MESSAGE_KEYS) if isinstance(message, dict) else type(message).__name__)
            _check_content(message.get("content"))
    except RecursionError as e:
        raise Refused("nested too deeply") from e
    return body


def betas(header: str | None) -> str | None:
    """The known part of ``anthropic-beta``."""

    return ",".join(b for b in (x.strip() for x in (header or "").split(",")) if b in BETAS) or None
