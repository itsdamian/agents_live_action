"""Record a Mock session as a HUD replay (specs/claude-session-lines, Task 26).

``python scripts/record_session_replay.py --out ../frontend/public/replay/recorded-session.jsonl``: the real app in this process,
a session line, one task whose work is split among three subagents, approved as soon as it waits. No Docker, no
API key, no database.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from serve_fake_session import make_app  # noqa: E402  (sets the environment first)

from fastapi.testclient import TestClient  # noqa: E402
from record_ws import to_replay  # noqa: E402

BASE = "/api/projects/demo"


def record(title: str) -> list[dict]:
    lines: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp, TestClient(make_app(Path(tmp), "demo", 0.6)) as client:
        assert client.post(f"{BASE}/pipelines", json={"id": "ai", "name": "AI 線", "mode": "session"}).status_code == 201
        with client.websocket_connect("/ws/demo") as ws:
            started = time.monotonic()
            while not lines or lines[-1]["event"] not in ("task:completed", "task:failed"):
                message = ws.receive_json()
                lines.append({**message, "t": int((time.monotonic() - started) * 1000)})
                if message["event"] == "snapshot":
                    task = client.post(f"{BASE}/tasks", json={"title": title, "pipeline": "ai"}).json()["task"]["id"]
                elif message["event"] == "task:awaiting_approval":
                    time.sleep(2.5)  # long enough to see the question
                    assert client.post(f"{BASE}/tasks/{task}/approve").status_code == 200
    return lines


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--title", default="加上搜尋功能 [team]")
    parser.add_argument("--min-gap-ms", type=int, default=250)
    args = parser.parse_args()
    lines = to_replay(record(args.title), args.min_gap_ms)
    Path(args.out).write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    print(f"{len(lines)} lines, {lines[-1]['t'] / 1000:.0f} s -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
