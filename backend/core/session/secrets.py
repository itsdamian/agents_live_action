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
    r"""(?ix)((?:(?<![\w-])[\w-]*(?:api[_-]?key|secret|token|passwd|password|private[_-]?key)["']?\s*[=:]\s*|\bbearer\s+)["']?)
    (?![$<{\s"'])([^\s"',;&|]{6,})"""
)

# The same in Chinese. Without a colon the value needs a digit: 密碼 bcrypt is no password.
_NAMED = re.compile(
    r"""((?:密碼|密码|口令|通行碼|金鑰|密鑰|密钥)\s*(?:[:：=＝「]\s*|(?:設為|设为|是|為|为)?\s*(?=[!-~]*\d)))(?![$<{]|[A-Z]+_[A-Z_]+\b)([!-~]{6,})"""
)


# As commands spell them. A value in quotes may have spaces; one that starts with - is the next option.
_VALUE = r"""(?!["']?[$<{]|["']{2}|-)('[^'\n]+'|"[^"\n]+"|(?:(?!["',;&|])[!-~])+)"""
_NAME = r"(?:api[_-]?key|secret|token|passwd|password|private[_-]?key)"
_COMMANDS = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"((?<![\w-])[\w-]*{_NAME}\s*=\s*)(?=[\"'])" + _VALUE,  # KEY='a b c'
    rf"((?<!\S)--[\w-]*{_NAME}\s+)" + _VALUE,
    r"(\b\w*(?:secret_access_key|session_token)\s+)" + _VALUE,  # aws configure set
    r"(\bauthorization:\s*(?!bearer\b)[\w-]+\s+)" + _VALUE,
    r"""(://[^\s:/@"']*:)(?![$<{])([^\s/@"']+)(?=@)""",
    r"""(\bcurl\b[^\n|;&]{0,300}?\s(?:-u|--user)[\s=]*["'][^\s:"'$]+:)(?![$<{])([^"'\n]+)""",
    r"""(\bcurl\b[^\n|;&]{0,300}?\s(?:-u|--user)[\s=]*[^\s:"'$]+:)""" + _VALUE,
    r"(\b(?:mysql|mariadb)\w*\b[^\n|;&]{0,300}?\s-p)" + _VALUE,
))


def hide(text: str) -> str:
    text = _TOKEN.sub(HIDDEN, text)
    for named in (*_COMMANDS, _ASSIGNED, _NAMED):
        text = named.sub(lambda m: m[1] + HIDDEN, text)
    return text


def has_secret(text: str) -> bool:
    return hide(text) != text
