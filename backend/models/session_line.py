"""Settings of a session line: one task is one Claude Code session (specs/claude-session-lines, plan S1).

Pure functions, errors as in :mod:`models.lineup`: ``{"field", "message"}``, the message in Traditional Chinese.
"""

from __future__ import annotations

from core.llm_client import ANTHROPIC_MODELS
from models.lineup import DISPLAY_NAME_MAX, Lineup, Seat

MODES = ("seats", "session")
LEAD_ID = "lead"
DELEGATIONS = ("auto", "encourage")
INSTRUCTIONS_MAX = 4000

BUDGET_MAX = 20.0  # USD for one task
DEFAULTS = {
    "lead_name": "Lead",
    "model": None,  # the project's
    "delegation": "auto",  # the lead decides alone; "encourage" asks it to share out independent parts
    "instructions": "",
    "max_concurrent": 4,
    "max_total": 10,
    "budget_usd": 2.0,
    "timeout_min": 30,
}
# field -> (label, lowest, highest, whole numbers only)
LIMITS = {
    "max_concurrent": ("同時人數", 1, 8, True),
    "max_total": ("累計人數", 0, 30, True),
    "budget_usd": ("費用上限", 0.1, BUDGET_MAX, False),
    "timeout_min": ("時間上限", 5, 120, True),
}


def _error(field: str, message: str) -> dict:
    return {"field": field, "message": message}


def _storable(text: str) -> bool:
    return not any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in text)  # PostgreSQL takes neither


def validate_mode(mode) -> list[dict]:
    return [] if mode in MODES else [_error("mode", f"mode 只能是 {'、'.join(MODES)}")]


def validate_session(value, *, field: str = "session") -> list[dict]:
    """Errors of the settings as given: any part of :data:`DEFAULTS`; ``None`` means all defaults."""

    if value is None:
        return []
    if not isinstance(value, dict):
        return [_error(field, "session 必須是物件或 null")]
    errors: list[dict] = []
    if extra := sorted(map(str, set(value) - set(DEFAULTS))):
        errors.append(_error(field, f"session 不接受這些欄位：{'、'.join(extra)}"))
    if "lead_name" in value:
        name = value["lead_name"]
        if not isinstance(name, str) or not name.strip() or len(name) > DISPLAY_NAME_MAX or not name.isprintable():
            errors.append(_error(f"{field}.lead_name", f"lead 的名稱必須是 1–{DISPLAY_NAME_MAX} 個字"))
    if value.get("model") is not None and value["model"] not in ANTHROPIC_MODELS:
        errors.append(_error(f"{field}.model", f"model 只能是 {'、'.join(ANTHROPIC_MODELS)} 其中之一"))
    if "delegation" in value and value["delegation"] not in DELEGATIONS:
        errors.append(_error(f"{field}.delegation", f"delegation 只能是 {'、'.join(DELEGATIONS)}"))
    if "instructions" in value:
        text = value["instructions"]
        if not isinstance(text, str) or len(text) > INSTRUCTIONS_MAX or not _storable(text):
            errors.append(_error(f"{field}.instructions", f"額外指示必須是文字，最多 {INSTRUCTIONS_MAX} 個字"))
    for name, (label, low, high, whole) in LIMITS.items():
        if name not in value:
            continue
        number = value[name]
        fits = isinstance(number, int if whole else (int, float)) and not isinstance(number, bool) and low <= number <= high
        if not fits:
            errors.append(_error(f"{field}.{name}", f"{label}必須是 {low}–{high} 的{'整數' if whole else '數字'}"))
    return errors


def session_lineup(pipeline_id: str, settings: dict) -> Lineup:
    """The one fixed seat of a session line; the subagents come and go on their own."""

    return Lineup(pipeline_id, (Seat(LEAD_ID, "make", False, settings["lead_name"], "帶隊完成整張任務", "beret"),))


def session_settings(value: dict | None) -> dict:
    """The full settings: what was given over the defaults."""

    return {**DEFAULTS, **(value or {})}
