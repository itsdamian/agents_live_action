"""The recorder keeps the envelope's line (F17): a recording of several lines plays each event on its
line's floor. A frame without one is written exactly as before."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "record_ws.py"
spec = importlib.util.spec_from_file_location("record_ws_lines", SCRIPT)
record_ws = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record_ws)


def test_a_frame_keeps_its_line_and_one_without_stays_as_before():
    lines = [
        {"t": 0, "event": "snapshot", "data": {}},
        {"t": 5, "event": "station:update", "data": {"station": "pm"}, "pipeline_id": "fast"},
        {"t": 6, "event": "station:update", "data": {"station": "pm"}, "pipeline_id": None},
    ]
    replay = record_ws.to_replay(lines, 300)
    assert replay == [
        {"t": 0, "event": "snapshot", "data": {}},
        {"t": 300, "event": "station:update", "data": {"station": "pm"}, "pipeline_id": "fast"},
        {"t": 600, "event": "station:update", "data": {"station": "pm"}},
    ]
    assert list(replay[2]) == ["t", "event", "data"]
