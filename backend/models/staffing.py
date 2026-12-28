"""The staffing proposal: which agents should work on a project, and why (plan section 8, D19; Task 38).

One list of seats in working order. A built-in seat, or an agent the project already has, is named by
its id only; a new agent brings its fields along. An LLM writes such a proposal as JSON and a person may edit it; both go through
:func:`validate_proposal`. The model can not choose a provider or a model: ``llm`` is accepted only
from a person (``allow_llm``), and the usual whitelist applies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, ValidationError

from models.lineup import (
    BUILTIN_SEATS,
    MAX_CUSTOM_AGENTS,
    Seat,
    validate_agent_fields,
    validate_agent_id,
    validate_lineup,
    validate_llm_choice,
    validate_llm_for_kind,
)

MIN_SEATS = 2
MAX_PROPOSED_SEATS = 6
SUMMARY_MAX = 500
LEAVING = "leaving"  # the "kind" of an agent that is being deleted: its id is taken, it takes no seat
REASON_MAX = 200
_BUILTIN = {seat.id: seat for seat in BUILTIN_SEATS}
_AGENT_FIELDS = ("display_name", "duty", "kind", "look", "prompt")
_JSON_BLOCK_RE = re.compile(r"^[ \t]*```json[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$", re.DOTALL | re.MULTILINE)


class ProposedSeat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    reason: str = ""
    # A new agent only; a built-in seat and an agent the project has leave them out.
    display_name: str | None = None
    duty: str | None = None
    kind: str | None = None
    look: str | None = None
    prompt: str | None = None
    llm: str | dict | None = None  # only from a person

    @property
    def new(self) -> bool:
        return self.id not in _BUILTIN and any(getattr(self, name) is not None for name in _AGENT_FIELDS)


class StaffingProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str = ""
    seats: list[ProposedSeat]

    def new_agents(self) -> list[ProposedSeat]:
        return [seat for seat in self.seats if seat.new]

    def to_dict(self) -> dict:
        return self.model_dump(exclude_none=True)


def default_proposal() -> dict:
    """The line every project starts with; what is offered when no usable proposal came back."""

    return {"summary": "沿用預設編制。", "seats": [{"id": s.id, "reason": s.duty} for s in BUILTIN_SEATS]}


def extract_json_block(text: str) -> str | None:
    """The last ```json block of an answer, or the whole answer when it is a bare JSON object.

    A fence inside a JSON string can not end the block early: a line break in a string is escaped,
    so it never stands at the start of a line.
    """

    blocks = _JSON_BLOCK_RE.findall(text)
    if blocks:
        return blocks[-1].strip()
    bare = text.strip()
    return bare if bare.startswith("{") and bare.endswith("}") else None


def _error(field: str, message: str) -> dict:
    return {"field": field, "message": message}


def parse_answer(text: str, existing: Mapping[str, str]) -> tuple[StaffingProposal | None, list[dict]]:
    """An LLM's answer as a proposal, or what is wrong with it (sent back to the LLM)."""

    block = extract_json_block(text)
    if block is None:
        return None, [_error("", "找不到 ```json 區塊")]
    try:
        data = json.loads(block)
    except (ValueError, RecursionError) as exc:
        return None, [_error("", f"不是合格的 JSON：{exc}")]
    return validate_proposal(data, existing)


def validate_proposal(
    data: object, existing: Mapping[str, str], *, allow_llm: bool = False
) -> tuple[StaffingProposal | None, list[dict]]:
    """``(proposal, [])`` or ``(None, errors)``; errors look like ``{"field": "seats[1].duty", "message"}``.

    ``existing`` maps the project's custom agents to their kinds. A proposal may seat them (by id
    alone) and add agents; it never changes what one is.
    """

    if not storable(data):
        return None, [_error("", "內容含有無法儲存的字元")]
    try:
        proposal = StaffingProposal.model_validate(data)
    except (ValidationError, RecursionError) as exc:
        if isinstance(exc, RecursionError):
            return None, [_error("", "資料巢狀太深")]
        return None, [_error(_where(e["loc"]), _schema_message(e)) for e in exc.errors()[:20]]

    errors: list[dict] = []
    if len(proposal.summary) > SUMMARY_MAX:
        errors.append(_error("summary", f"摘要最多 {SUMMARY_MAX} 個字"))
    right_size = MIN_SEATS <= len(proposal.seats) <= MAX_PROPOSED_SEATS
    if not right_size:
        errors.append(_error("seats", f"提案要有 {MIN_SEATS}–{MAX_PROPOSED_SEATS} 個座位"))
    if len(existing) + len(proposal.new_agents()) > MAX_CUSTOM_AGENTS:
        errors.append(_error("seats", f"一個專案最多 {MAX_CUSTOM_AGENTS} 個自訂 agent"))
    roster: dict[str, object] = {**_BUILTIN, **existing}
    seen: set[str] = set()
    unknown = False
    for i, seat in enumerate(proposal.seats):
        at = f"seats[{i}]"
        if len(seat.reason) > REASON_MAX:
            errors.append(_error(f"{at}.reason", f"理由最多 {REASON_MAX} 個字"))
        if seat.llm is not None and not allow_llm:
            errors.append(_error(f"{at}.llm", "不能指定模型"))
        elif seat.llm is not None:
            errors += [_error(f"{at}.llm", e["message"]) for e in validate_llm_choice(seat.llm)]
        if seat.id in seen:
            errors.append(_error(f"{at}.id", f"「{seat.id}」已經坐在前面了，同一個 id 不能用兩次"))
            continue
        seen.add(seat.id)
        if seat.id not in _BUILTIN and not seat.new and existing.get(seat.id, LEAVING) == LEAVING:
            errors.append(_error(f"{at}.id", f"專案裡沒有「{seat.id}」這個 agent（可能已經刪除），請移除這個座位"))
            unknown = True
            continue
        if seat.id in existing and not seat.new:
            errors += [_error(f"{at}.llm", e["message"]) for e in validate_llm_for_kind(existing[seat.id], seat.llm)]
            continue
        if seat.id in _BUILTIN:
            errors += [_error(f"{at}.{name}", "內建座位的這個欄位不能改")
                       for name in _AGENT_FIELDS if getattr(seat, name) is not None]
            continue
        own = validate_agent_id(seat.id)
        if seat.id in existing:
            own.append(_error("id", f"已經有「{seat.id}」這個 agent 了，請換一個 id"))
        own += validate_agent_fields(display_name=seat.display_name, duty=seat.duty, prompt=seat.prompt,
                                     kind=seat.kind, look=seat.look)
        if seat.kind == "run":  # needs an image and commands, which a proposal can not know
            own.append(_error("kind", "提案的 agent 只能是 make 或 check"))
        errors += [_error(f"{at}.{e['field']}", e["message"]) for e in own]
        roster[seat.id] = Seat(seat.id, seat.kind or "make", False, "", "", "")
    if right_size and not unknown:  # its own limits would only confuse; a repeated id is reported at its seat
        errors += validate_lineup(list(dict.fromkeys(seat.id for seat in proposal.seats)), roster)
    return (None, _unique(errors)) if errors else (proposal, [])


def storable(data: object) -> bool:
    """Whether every text in JSON data can be stored: PostgreSQL takes no NUL, UTF-8 no lone surrogate."""

    try:
        text = json.dumps(data, ensure_ascii=False)
    except RecursionError:
        return False
    # json.dumps writes a NUL as an escape; an escaped backslash in front of it is just text.
    if re.search(r"(?<!\\)(?:\\\\)*\\u0000", text):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _where(loc: tuple) -> str:
    text = ""
    for part in loc:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else str(part)
    return text[:80]


def _schema_message(error: dict) -> str:
    kind = error["type"]
    if kind == "extra_forbidden":
        return "不接受這個欄位"
    if kind == "missing":
        return "缺少這個欄位"
    return "型別不對"


def _unique(errors: list[dict]) -> list[dict]:
    return [e for i, e in enumerate(errors) if e not in errors[:i]]


# ---------------------------------------------------------------------------
# Without a real LLM: rules on the scan
# ---------------------------------------------------------------------------

_DESIGNER = {
    "id": "designer", "display_name": "設計師", "duty": "定畫面與操作流程", "kind": "make", "look": "beret",
    "prompt": "你是介面設計師。根據規格列出每個畫面的版面、狀態（載入、空白、錯誤）與操作流程，並說明無障礙需求。只寫設計，不寫程式。",
}
_WRITER = {
    "id": "writer", "display_name": "文件", "duty": "更新說明文件", "kind": "make", "look": "bow",
    "prompt": "你是技術寫作者。根據規格與程式碼的改動，列出需要更新的文件並寫出更新後的段落，用語要和既有文件一致。",
}
_SECURITY = {
    "id": "security", "display_name": "資安", "duty": "檢查安全問題", "kind": "check", "look": "visor",
    "prompt": "你是資安審查員。檢查程式碼與設定：權限、輸入驗證、機密外洩、相依套件與容器設定。只有會造成實際風險的問題才判定不通過，並說明怎麼修。",
}


def mock_proposal(scan: dict, existing: Mapping[str, str]) -> dict:
    """The proposal of the Mock mode: fixed rules on what the scan found."""

    signals = scan["signals"]
    base = {seat["id"]: seat for seat in default_proposal()["seats"]}
    seats, found = [base["pm"]], []
    if signals["frontend"]:
        found.append("前端")
        seats.append({**_DESIGNER, "reason": "專案有前端畫面，先定好版面和流程再寫程式。"})
    seats.append(base["swe"])
    if signals["docs"]:
        found.append("不少文件")
        seats.append({**_WRITER, "reason": f"專案有 {scan['doc_count']} 份文件，改了程式要一起更新。"})
    risky = [label for key, label in (("docker", "容器設定"), ("terraform", "Terraform"), ("auth", "登入驗證")) if signals[key]]
    if risky:
        found += risky
        seats.append({**_SECURITY, "reason": f"專案有{'、'.join(risky)}，出貨前要檢查安全。"})
    seats.append(base["qa"])
    room, left_out, line = MAX_CUSTOM_AGENTS - len(existing), False, []
    for seat in seats:
        if seat["id"] in _BUILTIN:
            line.append(seat)
            continue
        if existing.get(seat["id"]) == seat["kind"]:  # hired before, perhaps changed by a person since
            line.append({"id": seat["id"], "reason": seat["reason"]})
            continue
        if room <= 0:
            left_out = True
            continue
        room -= 1
        line.append(seat)
        name, n = seat["id"], 2
        while seat["id"] in existing:
            seat["id"], n = f"{name}-{n}", n + 1
    summary = f"看到{'、'.join(found)}，在預設編制之外安排了專門的同事。" if found else "沒有特別的線索，建議沿用預設編制。"
    if left_out:
        summary = (f"看到{'、'.join(found)}，但自訂 agent 最多 {MAX_CUSTOM_AGENTS} 個，名額不夠，沒有把建議的人都排進來。"
                   "先刪除用不到的，再評估一次。")
    return {"summary": summary, "seats": line}
