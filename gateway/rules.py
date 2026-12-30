"""What a session may ask of Claude (plan S3). Only known fields pass, so a new API feature stays closed
until somebody looks at it. The lists hold what the pinned Claude Code CLI sends (``tools/fake_claude``
records it); check them again when the CLI version changes.
"""

from __future__ import annotations

FIELDS = {
    "context_management", "max_tokens", "messages", "metadata", "model", "output_config", "stream", "system",
    "thinking", "tools", "tool_choice", "stop_sequences", "temperature",
}
BETAS = {
    "claude-code-20250219", "interleaved-thinking-2025-05-14", "context-management-2025-06-27",
    "per-turn-control-2026-07-01", "mid-conversation-tool-changes-2026-07-01", "thinking-token-count-2026-05-13",
    "advanced-tool-use-2025-11-20", "effort-2025-11-24", "thinking-display-updates-2026-08-18",
}
# A source of another type makes Claude's servers fetch something (``url``) or read the account's files.
SOURCES = {"base64", "text", "content"}


class Refused(Exception):
    """The request may not be sent; the message goes back to the session."""


def _check_tool(tool: object) -> None:
    # A tool with a type of its own runs on Claude's servers (web search, code execution, ...): a way out
    # of the closed network. The tools of the CLI have no type and run in the container.
    if not isinstance(tool, dict) or tool.get("type", "custom") != "custom":
        kind = tool.get("type") if isinstance(tool, dict) else None
        raise Refused(f"tool type not allowed: {str(kind)[:60]}")


def _check_blocks(content: object) -> None:
    if not isinstance(content, list):
        return  # plain text
    for block in content:
        if not isinstance(block, dict):
            continue
        source = block.get("source")
        if isinstance(source, dict):
            if source.get("type") not in SOURCES:
                raise Refused(f"source type not allowed: {str(source.get('type'))[:60]}")
            _check_blocks(source.get("content"))
        if block.get("type") == "tool_addition" and (block.get("tool") or {}).get("type") != "tool_reference":
            _check_tool(block.get("tool"))
        _check_blocks(block.get("content"))


def check(body: object, models: set[str]) -> dict:
    """The request body when it is allowed; raises :class:`Refused`."""

    if not isinstance(body, dict):
        raise Refused("the body must be a JSON object")
    if unknown := sorted(set(body) - FIELDS):
        raise Refused(f"fields not allowed: {', '.join(unknown)[:200]}")
    if body.get("model") not in models:
        raise Refused(f"model not allowed: {str(body.get('model'))[:60]}")
    if type(body.get("max_tokens", 0)) is not int:  # a float would slip past the limit
        raise Refused("max_tokens must be an integer")
    for tool in body.get("tools") or []:
        _check_tool(tool)
    for message in body.get("messages") or []:
        if isinstance(message, dict):
            _check_blocks(message.get("content"))
    return body


def betas(header: str | None) -> str | None:
    """The known part of ``anthropic-beta``."""

    return ",".join(b for b in (x.strip() for x in (header or "").split(",")) if b in BETAS) or None
