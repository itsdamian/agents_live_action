"""Texts that look like a key or a password: hidden in what is shown, refused in what is kept."""

from __future__ import annotations

import re

HIDDEN = "[已隱藏]"

_TOKEN = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|ala-[A-Za-z0-9_-]{20,}|gh[opsur]_[A-Za-z0-9]{20,}|github_pat_\w{20,}"
    r"|xox[abeoprs]-[A-Za-z0-9-]{10,}|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
# NAME_KEY=value, password: value, Authorization: Bearer value. The name stays, the value goes. A value
# that is only a reference ($VAR, ${VAR}, <placeholder>) says nothing secret.
_ASSIGNED = re.compile(
    r"""(?ix)((?:[\w-]*(?:api[_-]?key|secret|token|passwd|password|private[_-]?key)["']?\s*[=:]\s*|\bbearer\s+)["']?)
    (?![$<{\s"'])([^\s"',;&|]{6,})"""
)


def hide(text: str) -> str:
    return _ASSIGNED.sub(lambda m: m[1] + HIDDEN, _TOKEN.sub(HIDDEN, text))


def has_secret(text: str) -> bool:
    return hide(text) != text
