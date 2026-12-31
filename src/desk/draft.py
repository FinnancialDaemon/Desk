"""The closed model-output schemas (desk.md section 6): AnalystDraft and CounselVerdict. Unknown keys are rejected, money is a
decimal string, text has the profile's length caps, and a derived field (never accepted from a model) fails the schema.

The same structure rules are what Registrar-Hub re-checks (`hub_bundle._check_plan`), so a draft that passes V1 and V2 can be
filed as-is; a draft that fails them cannot be represented in a bundle and is filed as a DISCARD placeholder (see pipeline)."""
from __future__ import annotations

import json
import re
from datetime import date

from .canon import DEC_RE, dec
from .errors import DeskError

BODY_KEYS = {"decision", "reasons", "plan", "catalysts", "risks", "evidence"}
PLAN_REQUIRED = {"ticker", "entry_price", "entry_zone", "entry_valid_until", "stop_price", "target_price", "time_stop_date", "earnings_window"}
PLAN_TEXT = {"invalidation", "rationale"}
PLAN_LISTS = {"entry_conditions", "exit_conditions"}
PLAN_KEYS = PLAN_REQUIRED | PLAN_TEXT | PLAN_LISTS
# D85: the two horizon grades are code-computed too, never from a model
DERIVED_NAMES = {"expected_profit_pct", "max_risk_pct", "risk_reward",
                 "horizon_sessions", "reference_price", "bars_as_of",
                 "horizon_grades"}
EARNINGS = ("NONE", "CONTAINED", "UNKNOWN")
SEVERITIES = ("low", "medium", "high")
VERDICTS = ("approve", "require_changes", "reject")
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
DATE_RE = re.compile(r"^\d{4}-\d\d-\d\d\Z", re.ASCII)
URL_RE = re.compile(r"^https?://[^\s\x00-\x1f\x7f]{1,500}\Z")
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}\Z")
FENCE = re.compile(r"\A```(?:json)?\s*\n(.*)\n```\s*\Z", re.S)


class DraftError(DeskError):
    """`rule` is the Validator rule the failure belongs to (V1 schema, V12 derived field)."""
    code = "invalid_draft"

    def __init__(self, rule: str, reason: str):
        super().__init__(reason)
        self.rule = rule


def _no_float(text):
    raise DraftError("V1", "a JSON number with a fraction or exponent: money and percentages are decimal strings")


def _no_const(tok):
    raise DraftError("V1", "a non-finite number")


def parse_json_object(text: str) -> dict:
    """The model's reply must be one JSON object (one markdown fence around it is tolerated). Nothing else."""
    if not isinstance(text, str):
        raise DraftError("V1", "the reply is not text")
    t = text.strip()
    m = FENCE.match(t)
    if m:
        t = m.group(1)
    try:
        obj = json.loads(t, parse_float=_no_float, parse_constant=_no_const)
    except DraftError:
        raise
    except (ValueError, RecursionError):
        raise DraftError("V1", "the reply is not a JSON object") from None
    if not isinstance(obj, dict):
        raise DraftError("V1", "the reply is not a JSON object")
    return obj


def forbidden_names(o, path="draft") -> list[str]:
    """V12: every place a derived field name appears as a key."""
    out = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k in DERIVED_NAMES:
                out.append(f"{path}.{k}")
            out += forbidden_names(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out += forbidden_names(v, f"{path}[{i}]")
    return out


def _bad(msg):
    raise DraftError("V1", msg)


def _closed(o, keys, what, required=None):
    if not isinstance(o, dict):
        _bad(f"{what} must be an object")
    extra, missing = set(o) - keys, (keys if required is None else required) - set(o)
    if extra or missing:
        _bad(f"{what}: unknown keys {sorted(extra)}, missing keys {sorted(missing)}")


def _text(v, what, cap):
    if not isinstance(v, str) or CTRL.search(v) or not v.strip():
        _bad(f"{what} must be non-empty text without control characters")
    if len(v) > cap:
        _bad(f"{what} is longer than {cap} characters (got {len(v)}; shorten by at least {len(v) - cap} characters)")


def _texts(v, what, cap, items):
    if not isinstance(v, list) or len(v) > items:
        _bad(f"{what} must be a list of at most {items} items")
    for i, x in enumerate(v):
        _text(x, f"{what}[{i}]", cap)


def _date(v, what) -> date:
    if not isinstance(v, str) or not DATE_RE.fullmatch(v):
        _bad(f"{what} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(v)
    except ValueError:
        _bad(f"{what} is not a date")


def _dec(v, what):
    try:
        return dec(v, what)
    except DeskError:
        _bad(f"{what} must be a decimal string")


def check_schema(body: dict, symbol: str, plan_date: date, profile) -> None:
    """V1. Raises DraftError('V1', reason) on the first failure. Price order is V2, not here."""
    cap, items = profile.text_max_chars, profile.list_max_items
    _closed(body, BODY_KEYS, "draft", {"decision", "reasons"})
    if body["decision"] not in ("DISCARD", "PROPOSE"):
        _bad("decision must be DISCARD or PROPOSE")
    _texts(body["reasons"], "reasons", cap, items)
    for k in ("catalysts", "risks"):
        if k in body:
            _texts(body[k], k, cap, items)
    if "evidence" in body:
        ev = body["evidence"]
        if not isinstance(ev, list) or len(ev) > items:
            _bad(f"evidence must be a list of at most {items} items")
        for i, e in enumerate(ev):
            _closed(e, {"ref", "note"}, f"evidence[{i}]", {"ref"})
            if not isinstance(e["ref"], str) or not URL_RE.fullmatch(e["ref"]):
                _bad(f"evidence[{i}].ref must be a URL")
            if "note" in e:
                _text(e["note"], f"evidence[{i}].note", cap)
    if body["decision"] == "DISCARD":
        if "plan" in body:
            _bad("a DISCARD draft has no plan")
        return
    if "plan" not in body:
        _bad("a PROPOSE draft needs a plan")
    p = body["plan"]
    _closed(p, PLAN_KEYS, "plan", PLAN_REQUIRED)
    if p["ticker"] != symbol:
        _bad("plan.ticker is not the candidate's symbol")
    for k in ("entry_price", "stop_price", "target_price"):
        _dec(p[k], k)
    _closed(p["entry_zone"], {"low", "high"}, "plan.entry_zone")
    _dec(p["entry_zone"]["low"], "entry_zone.low")
    _dec(p["entry_zone"]["high"], "entry_zone.high")
    valid, tstop = _date(p["entry_valid_until"], "entry_valid_until"), _date(p["time_stop_date"], "time_stop_date")
    if not (plan_date <= valid <= tstop):
        _bad("dates: plan_date <= entry_valid_until <= time_stop_date must hold")
    for k in PLAN_TEXT & set(p):
        _text(p[k], f"plan.{k}", cap)
    for k in PLAN_LISTS & set(p):
        _texts(p[k], f"plan.{k}", cap, items)
    if p["earnings_window"] not in EARNINGS:
        _bad("earnings_window must be NONE, CONTAINED or UNKNOWN")


def check_verdict(obj: dict, expected_round: int, profile) -> dict:
    """The Counsel's verdict: {verdict, concerns: [{severity, text}], round}; the round must be the one asked for."""
    _closed(obj, {"verdict", "concerns", "round"}, "verdict")
    if obj["verdict"] not in VERDICTS:
        _bad("verdict must be approve, require_changes or reject")
    if isinstance(obj["round"], bool) or obj["round"] != expected_round:
        _bad("round does not match the round asked for")
    c = obj["concerns"]
    if not isinstance(c, list) or len(c) > profile.list_max_items:
        _bad("concerns must be a short list")
    for i, x in enumerate(c):
        _closed(x, {"severity", "text"}, f"concerns[{i}]")
        if x["severity"] not in SEVERITIES:
            _bad("severity must be low, medium or high")
        _text(x["text"], f"concerns[{i}].text", profile.text_max_chars)
    return {"verdict": obj["verdict"], "concerns": [dict(x) for x in c], "round": obj["round"]}
