"""The deterministic Validator (desk.md section 7, V1 to V12). Code only, no model. Thresholds are the owner's profile; with no
profile every draft is `invalid:no_profile`. Returns a ValidatorReport dict in the shape Registrar-Hub stores:
{valid, rules: [{rule, passed, detail}], derived, profile_hash, bars_as_of}. `detail` is numeric only (no model text)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import calendar as cal
from .canon import CTX, dec, pct, q6
from .draft import DraftError, check_schema, forbidden_names
from .profile import MAX_TIME_STOP_SESSIONS, Profile
from .snapshot import Snapshot

DERIVED_KEYS = ("expected_profit_pct", "max_risk_pct", "risk_reward", "horizon_sessions", "reference_price")


def _d(s):
    return Decimal(s)


def derive(plan: dict, snap: Snapshot, plan_date: date) -> dict:
    """The computed fields (never from a model). Same formulas as Registrar-Hub's recomputation."""
    entry, stop, target = _d(plan["entry_price"]), _d(plan["stop_price"]), _d(plan["target_price"])
    return {"expected_profit_pct": q6(pct(target - entry, entry)), "max_risk_pct": q6(pct(entry - stop, entry)),
            "risk_reward": q6(CTX.divide(target - entry, entry - stop)),
            "horizon_sessions": cal.sessions_between(plan_date, date.fromisoformat(plan["time_stop_date"])),
            "reference_price": str(snap.reference_price)}


def _r(rule, passed, detail):
    return {"rule": rule, "passed": bool(passed), "detail": detail}


def validate(draft: dict, snap: Snapshot, profile: Profile | None) -> dict:
    ts = snap.bars_as_of.strftime("%Y-%m-%dT%H:%M:%SZ")
    ph = profile.hash if profile else "none"
    if profile is None:
        return {"valid": False, "rules": [_r("PROFILE", False, "no_profile")], "derived": None, "profile_hash": ph, "bars_as_of": ts}
    report = lambda rules, derived=None: {"valid": all(r["passed"] for r in rules), "rules": rules, "derived": derived,   # noqa: E731
                                          "profile_hash": ph, "bars_as_of": ts}
    plan_date = snap.plan_date
    rules = []
    bad = forbidden_names(draft)
    rules.append(_r("V12", not bad, f"derived_fields_supplied={len(bad)}"))
    if bad:
        return report(rules)
    try:
        check_schema(draft, snap.symbol, plan_date, profile)
        rules.append(_r("V1", True, "schema_ok=1"))
    except DraftError:
        rules.append(_r("V1", False, "schema_ok=0"))
        return report(rules)
    ev_ok = all(e["ref"] in snap.served for e in draft.get("evidence", []))
    n_unserved = sum(1 for e in draft.get("evidence", []) if e["ref"] not in snap.served)
    inst = snap.instrument
    covered = inst.get("kind") in ("stock", "etf") and inst.get("covered") is True
    rules.append(_r("V10", ev_ok, f"unserved_refs={n_unserved}"))
    rules.append(_r("V11", covered, f"covered_stock_or_etf={int(covered)}"))
    if draft["decision"] == "DISCARD":
        return report(rules)
    p = draft["plan"]
    entry, stop, target = _d(p["entry_price"]), _d(p["stop_price"]), _d(p["target_price"])
    lo, hi = _d(p["entry_zone"]["low"]), _d(p["entry_zone"]["high"])
    order = 0 < stop < lo <= entry <= hi < target
    rules.append(_r("V2", order, f"stop={stop} low={lo} entry={entry} high={hi} target={target}"))
    if not order:
        return report(rules)
    valid, tstop = date.fromisoformat(p["entry_valid_until"]), date.fromisoformat(p["time_stop_date"])
    n_stop = cal.sessions_between(plan_date, tstop)
    rules.append(_r("V3", 1 <= n_stop <= MAX_TIME_STOP_SESSIONS, f"sessions={n_stop} max={MAX_TIME_STOP_SESSIONS}"))
    n_valid = cal.sessions_between(plan_date, valid)
    rules.append(_r("V4", n_valid <= profile.max_entry_valid_sessions, f"sessions={n_valid} max={profile.max_entry_valid_sessions}"))
    last = snap.reference_price
    dist = abs(pct(entry - last, last))
    rules.append(_r("V5", dist <= profile.max_entry_dist_pct, f"distance_pct={q6(dist)} max={profile.max_entry_dist_pct}"))
    atr = snap.atr_pct_15()
    if atr is None or atr == 0:
        rules.append(_r("V6", False, "atr_pct_15=unavailable"))
    else:
        mult = CTX.divide(pct(entry - stop, entry), atr)
        rules.append(_r("V6", profile.stop_atr_min <= mult <= profile.stop_atr_max,
                        f"stop_atr_multiple={q6(mult)} min={profile.stop_atr_min} max={profile.stop_atr_max}"))
    d = derive(p, snap, plan_date)
    rr = _d(d["risk_reward"])
    rules.append(_r("V7", rr >= profile.min_risk_reward, f"risk_reward={d['risk_reward']} min={profile.min_risk_reward}"))
    adv = snap.avg_dollar_volume()
    rules.append(_r("V8", adv is not None and adv >= profile.min_avg_dollar_volume,
                    f"avg_dollar_volume={'unavailable' if adv is None else q6(adv)} min={profile.min_avg_dollar_volume}"))
    flag = p["earnings_window"]
    if not snap.earnings_known:
        ok, det = flag == "UNKNOWN", "earnings=unknown"
    elif snap.earnings_date is not None and plan_date <= snap.earnings_date <= tstop:
        ok, det = flag == "CONTAINED", "earnings_in_window=1"
    else:
        ok, det = flag in ("NONE", "UNKNOWN"), "earnings_in_window=0"
    rules.append(_r("V9", ok, det))
    return report(rules, d)
