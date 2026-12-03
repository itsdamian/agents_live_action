"""Shared-secret auth for the runner API (plan E7).

The token is generated on first start and written to a file on a named volume
(`runner-secret`); the backend mounts the same volume read-only and reads it.
Users never configure a secret by hand.
"""
from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

from fastapi import Header, HTTPException, Request

DEFAULT_TOKEN_FILE = "/run/runner-secret/token"


def load_or_create_token(path: str | os.PathLike[str]) -> str:
    """Return the token in `path`, creating it (mode 0600) if it does not exist."""
    p = Path(path)
    if p.exists():
        token = p.read_text().strip()
        if token:
            return token
    p.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    # O_EXCL-less on purpose: an empty leftover file is replaced; mode set at creation.
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def require_token(request: Request, authorization: str | None = Header(default=None)) -> None:
    """FastAPI dependency: 401 unless `Authorization: Bearer <token>` matches."""
    expected: str = request.app.state.token
    scheme, _, given = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing token",
                            headers={"WWW-Authenticate": "Bearer"})
