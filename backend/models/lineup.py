"""Seats, lineups and the rules for custom agents (plan section 4.2, D17, D21).

A *seat* is one place on an assembly line: a built-in station (``pm`` / ``swe`` / ``qa``)
or a custom agent the user added. A *lineup* is the ordered seats of one pipeline. The
default lineup is the three built-ins, which is exactly the pipeline that existed before
custom agents.

The validators here are pure functions returning a list of errors
(``{"field": ..., "message": <Traditional Chinese>}``), empty when the input is fine, so the
REST layer can put them into a 422 ``errors`` list as they are.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass

from core.llm_client import ANTHROPIC_MODELS

# make: writes something; check: judges what is upstream; run: no LLM, runs the project's
# build/test commands in a sandbox (execution-station spec, R1) and reports what happened.
KINDS = ("make", "check", "run")
LOOKS = ("cap", "glasses", "headset", "bow", "antenna", "beret", "visor")
KIND_HINT = "kind 只能是 make、check 或 run"

# Lower-case letter first, then 1-23 of [a-z0-9-]. ``\Z`` (not ``$``): no trailing newline.
AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,23}\Z")

# Built-in agents, LangGraph node names of the pipeline graph and words used in REST paths.
RESERVED_IDS = frozenset({
    "pm", "swe", "qa", "devops",
    "intake", "gate_enter", "gate_wait", "gate_exit", "rework", "done", "fail",
    "lead",  # the one seat of a session line
    "start", "end", "main", "agents", "pipelines", "history", "new", "export", "import",
})

DISPLAY_NAME_MAX = 14
DUTY_MAX = 24
PROMPT_MAX = 2000
MAX_CUSTOM_AGENTS = 16
MAX_SEATS = 8
MAX_PIPELINES = 3

DEFAULT_PIPELINE_ID = "main"
DEFAULT_PIPELINE_NAME = "主線"


@dataclass(frozen=True)
class Seat:
    id: str
    kind: str  # "make" | "check" | "run"
    builtin: bool
    display_name: str
    duty: str
    look: str

    def snapshot(self) -> dict:
        """The seat as kept in ``task_runs.seats`` (``SeatSnapshot``)."""

        return {"id": self.id, "display_name": self.display_name, "look": self.look, "kind": self.kind}


@dataclass(frozen=True)
class Lineup:
    pipeline_id: str
    seats: tuple[Seat, ...]

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(seat.id for seat in self.seats)

    def signature(self) -> tuple[tuple[str, str], ...]:
        """What the graph's shape depends on (compiled graphs are cached by it, plan 5.1)."""

        return tuple((seat.id, seat.kind) for seat in self.seats)

    def is_default(self) -> bool:
        return self.signature() == DEFAULT_LINEUP.signature()

    def seat(self, seat_id: str) -> Seat:
        for seat in self.seats:
            if seat.id == seat_id:
                return seat
        raise KeyError(seat_id)

    def index(self, seat_id: str) -> int:
        return self.ids.index(seat_id)


BUILTIN_SEATS: tuple[Seat, ...] = (
    Seat("pm", "make", True, "PM", "把需求拆成規格", "glasses"),
    Seat("swe", "make", True, "SWE", "照規格寫程式", "headset"),
    Seat("qa", "check", True, "QA", "測試並決定過不過", "cap"),
)

DEFAULT_LINEUP = Lineup(DEFAULT_PIPELINE_ID, BUILTIN_SEATS)


@dataclass(frozen=True)
class AgentView:
    """An agent as the frontend sees it (plan section 6.3, FROZEN)."""

    id: str
    display_name: str
    duty: str
    kind: str
    look: str
    builtin: bool
    llm: str | dict | None
    effective_llm: dict

    @classmethod
    def from_seat(cls, seat: Seat, *, llm, effective_llm: dict) -> AgentView:
        return cls(seat.id, seat.display_name, seat.duty, seat.kind, seat.look, seat.builtin,
                   deepcopy(llm), deepcopy(effective_llm))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "duty": self.duty,
            "kind": self.kind,
            "look": self.look,
            "builtin": self.builtin,
            "llm": deepcopy(self.llm),
            "effective_llm": deepcopy(self.effective_llm),
        }


# -- validators ---------------------------------------------------------------------------------


def _error(field: str, message: str) -> dict:
    return {"field": field, "message": message}


def validate_agent_id(agent_id: str) -> list[dict]:
    if not isinstance(agent_id, str) or not AGENT_ID_RE.match(agent_id):
        return [_error("id", "id 必須是 2–24 個字元，小寫英文字母開頭，只能含小寫英數字與 -")]
    if agent_id in RESERVED_IDS:
        return [_error("id", f"id「{agent_id}」是保留字，請換一個")]
    return []


def _has_control_or_format(text: str) -> bool:
    return any(unicodedata.category(ch) in ("Cc", "Cf") for ch in text)


def _text_errors(field: str, label: str, value, maximum: int) -> list[dict]:
    if not isinstance(value, str) or not value.strip():
        return [_error(field, f"{label}不能是空的")]
    if len(value) > maximum:
        return [_error(field, f"{label}最多 {maximum} 個字")]
    return []


def validate_agent_fields(
    *, display_name, duty, prompt, kind, look, agent_id: str | None = None
) -> list[dict]:
    """Errors of a custom agent's editable fields (and of ``agent_id`` when one is given)."""

    errors: list[dict] = []
    if agent_id is not None:
        errors += validate_agent_id(agent_id)
    name_errors = _text_errors("display_name", "名字", display_name, DISPLAY_NAME_MAX)
    if not name_errors and _has_control_or_format(display_name):
        name_errors = [_error("display_name", "名字不能含控制字元或格式字元")]
    errors += name_errors
    errors += _text_errors("duty", "職責", duty, DUTY_MAX)
    if kind == "run":
        # The execution station never calls an LLM, so there is no prompt to write.
        if isinstance(prompt, str) and prompt.strip() or (prompt is not None and not isinstance(prompt, str)):
            errors.append(_error("prompt", "執行站（run）不呼叫 LLM，不需要 prompt"))
    else:
        errors += _text_errors("prompt", "prompt ", prompt, PROMPT_MAX)
        if isinstance(prompt, str) and "\x00" in prompt:
            errors.append(_error("prompt", "prompt 含有無法儲存的字元"))
    if kind not in KINDS:
        errors.append(_error("kind", KIND_HINT))
    if look not in LOOKS:
        errors.append(_error("look", f"造型只能是 {'、'.join(LOOKS)} 其中之一"))
    return errors


def derive_agent_id(display_name: str, existing: Collection[str]) -> str:
    """An id built from ``display_name``; ``agent-NN`` when that gives nothing usable."""

    slug = re.sub(r"[^a-z0-9]+", "-", display_name.lower()).strip("-")
    slug = slug[:24].rstrip("-")
    if not validate_agent_id(slug) and slug not in existing:
        return slug
    n = 1
    while f"agent-{n:02d}" in existing:
        n += 1
    return f"agent-{n:02d}"


def _kind_of(value) -> str | None:
    return value.kind if isinstance(value, Seat) else value


def validate_lineup(seat_ids: Sequence[str], roster: Mapping[str, object]) -> list[dict]:
    """Errors of a pipeline's seats. ``roster`` maps every agent id to its kind (or its Seat)."""

    seat_ids = list(seat_ids)
    errors: list[dict] = []
    if not 1 <= len(seat_ids) <= MAX_SEATS:
        errors.append(_error("seats", f"一條線要有 1–{MAX_SEATS} 個座位"))
    duplicates = sorted({s for s in seat_ids if seat_ids.count(s) > 1})
    if duplicates:
        errors.append(_error("seats", f"座位重複：{'、'.join(duplicates)}"))
    unknown = [s for s in seat_ids if s not in roster]
    if unknown:
        errors.append(_error("seats", f"沒有這個 agent：{'、'.join(unknown)}"))
    kinds = [_kind_of(roster[s]) for s in seat_ids if s in roster]
    if seat_ids and "make" not in kinds:
        errors.append(_error("seats", "至少要有一個 make 型的座位"))
    if seat_ids and seat_ids[0] in roster and _kind_of(roster[seat_ids[0]]) == "check":
        errors.append(_error("seats", "第一席不能是 check 型（它沒有東西可以檢查）"))
    # An execution station runs what a make seat wrote, so one has to come before it.
    seen_make = False
    for seat_id in seat_ids:
        kind = _kind_of(roster[seat_id]) if seat_id in roster else None
        if kind == "make":
            seen_make = True
        elif kind == "run" and not seen_make:
            errors.append(_error("seats", f"「{seat_id}」是執行站（run），前方至少要有一個 make 型的座位"))
    return errors


class InvalidLineup(ValueError):
    """A lineup that can not run; ``errors`` are ``{"field", "message"}`` dicts."""

    def __init__(self, errors: list[dict]) -> None:
        self.errors = errors
        super().__init__("invalid lineup: " + "; ".join(e["message"] for e in errors))


def lineup_errors(lineup: Lineup) -> list[dict]:
    """Errors of a ``Lineup`` object: its seat ids and kinds, then ``validate_lineup``'s rules."""

    builtins = {seat.id: seat for seat in BUILTIN_SEATS}
    errors: list[dict] = []
    for seat in lineup.seats:
        if seat.builtin:
            real = builtins.get(seat.id)
            if real is None or real.kind != seat.kind:
                errors.append(_error("seats", f"「{seat.id}」不是內建的座位"))
            continue
        errors += validate_agent_id(seat.id)
        if seat.kind not in KINDS:
            errors.append(_error("kind", KIND_HINT))
    errors += validate_lineup(lineup.ids, {seat.id: seat for seat in lineup.seats})
    return errors


def validate_llm_for_kind(kind: str, llm) -> list[dict]:
    """An execution station (``run``) calls no LLM, so its ``llm`` has to stay empty."""

    if kind == "run" and llm is not None:
        return [_error("llm", "執行站（run）不呼叫 LLM，llm 必須是空的")]
    return []


def short_image_name(image: str | None) -> str:
    """``ghcr.io/x/golang:1.27-bookworm@sha256:...`` -> ``golang:1.27-bookworm`` (for badges)."""

    if not image:
        return "(未設定)"
    return image.split("@", 1)[0].rsplit("/", 1)[-1]


def sandbox_effective_llm(image: str | None) -> dict:
    """``AgentView.effective_llm`` of an execution seat (plan E1): the sandbox, not a model."""

    return {"provider": "sandbox", "model": short_image_name(image), "source": "execution", "mock_reason": None}


def validate_llm_choice(value, *, allow_null: bool = True) -> list[dict]:
    """Errors of an ``llm`` setting (plan D21).

    Accepted: ``None`` (follow the project default; only where ``allow_null``), ``"mock"``,
    ``{"provider": "mock"}`` and ``{"provider": "anthropic", "model": <whitelisted>}``.
    ``api_key_env`` (or any other key) is refused: the provider decides the env var.
    """

    if value is None:
        return [] if allow_null else [_error("llm", "llm 不能是空的")]
    if value == "mock":
        return []
    if not isinstance(value, dict):
        return [_error("llm", "llm 只能是 \"mock\" 或 {\"provider\", \"model\"}")]
    if "api_key_env" in value:
        return [_error("llm", "不接受 api_key_env：金鑰的環境變數由 provider 決定")]
    extra = sorted(set(value) - {"provider", "model"})
    if extra:
        return [_error("llm", f"llm 不接受這些欄位：{'、'.join(map(str, extra))}")]
    provider = value.get("provider")
    if provider == "mock":
        return []
    if provider != "anthropic":
        return [_error("llm", "provider 只能是 mock 或 anthropic")]
    if value.get("model") not in ANTHROPIC_MODELS:
        return [_error("llm", f"model 只能是 {'、'.join(ANTHROPIC_MODELS)} 其中之一")]
    return []


def execution_mode_for(lineup: Lineup, seat_id: str, templates) -> tuple[str, str] | None:
    """The prompt mode of a seat in a lineup with run seats (execution-station plan E6, and
    live-action-hud plan 10.2a E-c3 for several run seats).

    ``templates`` maps each run seat's id to its template (a plain string is taken as the template of
    every run seat, the single-seat form). ``("manifest", "go")`` for a make seat with run seats after
    it, ``("report", "go")`` for a check seat with run seats in front of it, else ``None`` (the
    text-only note stays). Several different templates are joined with commas in seat order
    (``"go,java"``), each once.
    """

    seats = lineup.seats
    if not any(seat.kind == "run" for seat in seats) or templates is None:
        return None
    if isinstance(templates, str):
        templates = {seat.id: templates for seat in seats if seat.kind == "run"}
    index = lineup.index(seat_id)
    kind = seats[index].kind

    def joined(run_seats) -> str | None:
        names = [templates.get(s.id) for s in run_seats if s.kind == "run"]
        unique = list(dict.fromkeys(n for n in names if n))
        return ",".join(unique) or None

    if kind == "make":
        after = joined(seats[index + 1:])
        return ("manifest", after) if after else None
    if kind == "check":
        before = joined(seats[:index])
        return ("report", before) if before else None
    return None


# -- several lines and choosing one (plan 10.1, 10.2a E-d) -------------------------------------------
# A project has 1-3 lines, exactly one of them the default. A task goes to the line it names; else to
# the first non-default line (in the order given, which the stores keep as "default first, then id")
# whose ``route`` matches it; else to the default. A rule is ``{"title_regex"?: str,
# "priority_in"?: [priority, ...]}``: every key given has to match (a regex anywhere in the title, case
# insensitive). The default line has no rule: it is where everything else goes.

ROUTE_KEYS = ("title_regex", "priority_in")
ROUTE_REGEX_MAX = 200
PRIORITIES = ("critical", "high", "medium", "low")


def validate_route(route, *, is_default: bool = False, field: str = "route") -> list[dict]:
    """Errors of one line's rule (``None`` = no rule, always fine)."""

    if route is None:
        return []
    if is_default:
        return [_error(field, "預設線不用設規則：其他線都不符合的任務就會走它")]
    if not isinstance(route, dict):
        return [_error(field, "規則必須是物件（title_regex、priority_in）或 null")]
    errors: list[dict] = []
    extra = sorted(set(route) - set(ROUTE_KEYS))
    if extra:
        errors.append(_error(field, f"規則只能有 title_regex、priority_in，多了：{'、'.join(map(str, extra))}"))
    if not any(k in route for k in ROUTE_KEYS):
        errors.append(_error(field, "規則至少要有 title_regex 或 priority_in 其中一個"))
    if "title_regex" in route:
        pattern = route["title_regex"]
        if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > ROUTE_REGEX_MAX:
            errors.append(_error(f"{field}.title_regex", f"title_regex 必須是 1–{ROUTE_REGEX_MAX} 字的正規表示式"))
        else:
            try:
                re.compile(pattern)
            except re.error as exc:
                errors.append(_error(f"{field}.title_regex", f"title_regex 不是合格的正規表示式：{exc}"))
    if "priority_in" in route:
        values = route["priority_in"]
        if (not isinstance(values, list) or not values or len(set(values)) != len(values)
                or not all(v in PRIORITIES for v in values)):
            errors.append(_error(f"{field}.priority_in", f"priority_in 必須是不重複的清單，值只能是 {'、'.join(PRIORITIES)}"))
    return errors


def validate_pipelines(pipelines: Sequence, roster: Mapping[str, object]) -> list[dict]:
    """Errors of a project's lines as a whole. Each item has ``id``, ``is_default``, ``seats`` and
    ``route`` (a ``PipelineRecord`` or anything alike); ``roster`` as for ``validate_lineup``.

    1-3 lines, distinct ids, exactly one default; every line checked on its own (``validate_lineup``,
    so a run seat needs a make seat in front of it *on that line*) and its rule. One agent may sit on
    several lines.
    """

    pipelines = list(pipelines)
    errors: list[dict] = []
    if not 1 <= len(pipelines) <= MAX_PIPELINES:
        errors.append(_error("pipelines", f"一個專案要有 1–{MAX_PIPELINES} 條線"))
    ids = [p.id for p in pipelines]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        errors.append(_error("pipelines", f"線的 id 重複：{'、'.join(duplicates)}"))
    if pipelines and sum(bool(p.is_default) for p in pipelines) != 1:
        errors.append(_error("pipelines", "必須剛好有一條預設線"))
    for p in pipelines:
        where = f"pipelines[{p.id}]"
        for e in validate_lineup(p.seats, roster):
            errors.append(_error(f"{where}.{e['field']}", e["message"]))
        errors += validate_route(getattr(p, "route", None), is_default=bool(p.is_default), field=f"{where}.route")
    return errors


def route_matches(route: Mapping | None, title: str, priority: str) -> bool:
    """Does a task with this title and priority match the rule? ``None`` matches nothing."""

    if not route:
        return False
    pattern = route.get("title_regex")
    if pattern is not None:
        try:
            if re.search(pattern, title or "", re.IGNORECASE) is None:
                return False
        except re.error:
            return False
    allowed = route.get("priority_in")
    if allowed is not None and str(priority) not in allowed:
        return False
    return True


def select_pipeline(pipelines: Sequence, *, requested: str | None, title: str,
                    priority: str) -> tuple[str, str | None]:
    """The line a task goes to, and a warning (Traditional Chinese) when its request can not be kept.

    ``pipelines`` as for ``validate_pipelines``, in order (default first, then by id). ``requested``
    is the task's own ``pipeline_id``: kept when that line exists; a line that no longer exists falls
    back to the default with a warning. Without one, the first non-default line whose rule matches,
    else the default.
    """

    pipelines = list(pipelines)
    default = next((p.id for p in pipelines if p.is_default), pipelines[0].id if pipelines else DEFAULT_PIPELINE_ID)
    if requested:
        if any(p.id == requested for p in pipelines):
            return requested, None
        return default, f"找不到任務指定的線「{requested}」，改走預設線「{default}」"
    for p in pipelines:
        if not p.is_default and route_matches(getattr(p, "route", None), title, priority):
            return p.id, None
    return default, None
