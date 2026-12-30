"""Sessions and what they spent (plan S3, S4). Everything is on disk, so a restart keeps the totals.

``<data>/<session>/session.json`` holds the limits and the hash of the token, ``usage.jsonl`` one line per
request. No request or answer text, no key and no token is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
COUNTS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")


def counts_of(usage: dict) -> dict[str, int]:
    """The five token counts that are billed, from the API's ``usage``."""

    written = usage.get("cache_creation_input_tokens") or 0
    hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    return {
        "input": usage.get("input_tokens") or 0, "output": usage.get("output_tokens") or 0,
        "cache_read": usage.get("cache_read_input_tokens") or 0, "cache_write_5m": written - hour, "cache_write_1h": hour,
    }


def cost_of(counts: dict[str, int], rates: dict) -> float:
    """Dollars. ``rates`` are dollars per million tokens; ``long`` replaces them above ``long.above`` prompt tokens."""

    long = rates.get("long")
    if long and sum(counts[c] for c in COUNTS if c != "output") > long["above"]:
        rates = long
    return sum(counts[c] * rates[c] for c in COUNTS) / 1_000_000


@dataclass
class Session:
    id: str
    models: dict[str, dict]
    budget_usd: float
    max_parallel: int
    max_output_tokens: int
    token_hash: str | None = None
    spent_usd: float = 0.0
    requests: int = 0
    active: int = 0
    refused: dict[str, int] = field(default_factory=dict)
    agents: dict[str, dict] = field(default_factory=dict)
    by_model: dict[str, dict] = field(default_factory=dict)  # what the backend puts into its usage records

    def add(self, entry: dict) -> None:
        self.spent_usd += entry["cost"]
        self.requests += 1
        # The container says which subagent asks, so this split is for display; the total does not need it.
        agent = self.agents.setdefault(entry["agent"] or "", {"cost": 0.0, "requests": 0, "models": {}, **dict.fromkeys(COUNTS, 0)})
        agent["cost"] += entry["cost"]
        agent["requests"] += 1
        agent["models"][entry["model"]] = agent["models"].get(entry["model"], 0) + 1
        for c in COUNTS:
            agent[c] += entry[c]
        model = self.by_model.setdefault(entry["model"], {"cost": 0.0, "input": 0, "output": 0})
        model["cost"] += entry["cost"]
        model["input"] += sum(entry[c] for c in COUNTS if c != "output")  # cached or not
        model["output"] += entry["output"]

    def view(self) -> dict:
        return {
            "id": self.id, "budget_usd": self.budget_usd, "spent_usd": round(self.spent_usd, 6), "requests": self.requests,
            "active": self.active, "capped": self.spent_usd >= self.budget_usd, "open": self.token_hash is not None,
            "refused": dict(self.refused), "agents": {k: {**v, "cost": round(v["cost"], 6)} for k, v in self.agents.items()},
            "by_model": {k: {**v, "cost": round(v["cost"], 6)} for k, v in self.by_model.items()},
        }


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Ledger:
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.sessions: dict[str, Session] = {}
        self._tokens: dict[str, str] = {}
        for path in sorted(self.root.glob("*/session.json")):
            session = Session(**json.loads(path.read_text()))
            usage = path.with_name("usage.jsonl")
            for line in usage.read_text().splitlines() if usage.exists() else ():
                try:
                    session.add(json.loads(line))
                except ValueError:
                    continue  # the last line of a killed process
            self.sessions[session.id] = session
            if session.token_hash:
                self._tokens[session.token_hash] = session.id

    def _save(self, s: Session) -> None:
        folder = self.root / s.id
        folder.mkdir(exist_ok=True)
        data = {k: getattr(s, k) for k in ("id", "models", "budget_usd", "max_parallel", "max_output_tokens", "token_hash")}
        temp = folder / "session.json.tmp"
        temp.write_text(json.dumps(data))
        temp.replace(folder / "session.json")

    def put(self, id: str, **limits) -> Session:
        """Create the session or change its limits; what it spent stays."""

        session = self.sessions.get(id)
        if session is None:
            session = self.sessions[id] = Session(id=id, **limits)
        else:
            for k, v in limits.items():
                setattr(session, k, v)
        self._save(session)
        return session

    def issue(self, session: Session) -> str:
        """A new token; the one before stops working."""

        self.revoke(session)
        token = f"ala-{secrets.token_urlsafe(32)}"
        session.token_hash = _hash(token)
        self._tokens[session.token_hash] = session.id
        self._save(session)
        return token

    def revoke(self, session: Session) -> None:
        if session.token_hash:
            self._tokens.pop(session.token_hash, None)
            session.token_hash = None
            self._save(session)

    def by_token(self, token: str) -> Session | None:
        return self.sessions.get(self._tokens.get(_hash(token), ""))

    def record(self, session: Session, model: str, agent: str | None, usage: dict, **more) -> None:
        counts = counts_of(usage)
        entry = {"at": round(time.time(), 3), "model": model, "agent": agent, **counts,
                 "cost": cost_of(counts, session.models[model]), **more}
        session.add(entry)
        if self.sessions.get(session.id) is session:  # not deleted while the request ran
            with open(self.root / session.id / "usage.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def delete(self, session: Session) -> None:
        self.revoke(session)
        self.sessions.pop(session.id, None)
        shutil.rmtree(self.root / session.id, ignore_errors=True)
