"""The deterministic Validator (desk.md section 7, V1 to V12). Code only, no model. Thresholds are the owner's profile; with no
profile every draft is `invalid:no_profile`. Returns a ValidatorReport dict in the shape Registrar-Hub stores:
{valid, rules: [{rule, passed, detail}], derived, profile_hash, bars_as_of}. `detail` is numeric only (no model text)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from . import calendar as cal
from .canon import CTX, dec, pct, q6
from .draft import DraftError, check_schema, forbidden_names
from .profile import MAX_TIME_STOP_SESSIONS, Profile
from .snapshot import Snapshot

# D85 (2026-12-26): every idea is graded for BOTH horizon classes, each
# grade carrying its class and session window. D-2026-12-26-21: when the
# two grades disagree on a 1-3 day trade, the DAY/SHORT grade wins.
DAY_SHORT, SWING = "DAY/SHORT", "SWING"
HORIZON_CLASSES = (DAY_SHORT, SWING)
# session windows per class: DAY/SHORT = 1-3 sessions, SWING = 5/10/15
HORIZON_SESSIONS = {DAY_SHORT: (1, 2, 3), SWING: (5, 10, 15)}
# FOLLOW-UP (separate repo, not edited here): Registrar's hub_bundle.py
# DERIVED_KEYS/IDEA_KEYS and the idea_grade table must accept
# "horizon_grades" and store one row per horizon class (D85).
DERIVED_KEYS = ("expected_profit_pct", "max_risk_pct", "risk_reward",
                "horizon_sessions", "reference_price", "horizon_grades")


def _d(s):
    return Decimal(s)


def horizon_grades(n_sessions: int) -> list[dict]:
    """D85: the two horizon grades of a plan, one per class, each with its
    session window. D-2026-12-26-21: on a 1-3 day trade the DAY/SHORT grade
    decides when the two disagree (short wins)."""
    short = HORIZON_SESSIONS[DAY_SHORT]
    deciding = DAY_SHORT if n_sessions in short else SWING
    out = []
    for hz in HORIZON_CLASSES:
        g = {"horizon": hz, "window_sessions": list(HORIZON_SESSIONS[hz])}
        g["decides"] = hz == deciding
        out.append(g)
    return out


def derive(plan: dict, snap: Snapshot, plan_date: date) -> dict:
    """The computed fields (never from a model). Same formulas as Registrar-Hub's recomputation."""
    entry, stop, target = _d(plan["entry_price"]), _d(plan["stop_price"]), _d(plan["target_price"])
    tstop = date.fromisoformat(plan["time_stop_date"])
    n = cal.sessions_between(plan_date, tstop)
    d = {"expected_profit_pct": q6(pct(target - entry, entry)),
         "max_risk_pct": q6(pct(entry - stop, entry)),
         "risk_reward": q6(CTX.divide(target - entry, entry - stop)),
         "horizon_sessions": n, "reference_price": str(snap.reference_price)}
    d["horizon_grades"] = horizon_grades(n)
    return d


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
    regime_ok, regime_det = _regime_pass(snap, profile, d)
    rules.append(_r("V13", regime_ok, f"V13_regime {regime_det}"))
    return report(rules, d)


def _profile_get(profile, key):
    """Read a profile key from raw; None when unset (never invent)."""
    return profile.raw.get(key)


def _regime_pass(snap, profile, derived):
    """V13_regime: VIX percentile vs lookback; when percentile >
    cutoff require stop distance (derived max_risk_pct) >= k*ATR.
    detail is numeric only. Refuses (not passed, detail names the
    problem) when a threshold is unset or the regime block is
    missing/stale."""
    keys = ("vix_percentile_cutoff", "vix_atr_multiple_k",
            "vix_lookback_sessions", "vix_max_stale_days")
    vals = {k: _profile_get(profile, k) for k in keys}
    missing = [k for k, v in vals.items() if v is None]
    if missing:
        return False, "missing " + ", ".join(missing)
    regime = getattr(snap, "regime", None)
    if regime is None:
        return False, "regime block missing (no _VIX bars watched?)"
    as_of = regime.get("as_of")
    if as_of is None:
        return False, "regime as_of missing"
    try:
        as_of_date = date.fromisoformat(str(as_of)[:10])
        age = (datetime.now(timezone.utc).date() - as_of_date).days
    except ValueError:
        return False, f"regime as_of unparseable {as_of!r}"
    if age < 0:
        return False, f"regime as_of in the future: age={age}"
    try:
        max_stale = int(vals["vix_max_stale_days"])
        if age > max_stale:
            return False, f"regime stale: age={age} max_stale_days={max_stale}"
        percentile = regime.get("percentile")
        if percentile is None:
            return False, "regime percentile missing"
        pct = Decimal(str(percentile))
        cutoff = Decimal(str(vals["vix_percentile_cutoff"]))
        if pct <= cutoff:
            return True, f"regime_percentile={pct} cutoff={cutoff}"
        atr = snap.atr_pct_15()
        stop = derived.get("max_risk_pct")
        k = Decimal(str(vals["vix_atr_multiple_k"]))
        if atr is None or atr == 0 or stop is None:
            return False, "atr or max_risk_pct unavailable"
        required = CTX.multiply(k, atr)
        ok = Decimal(str(stop)) >= required
        return ok, f"max_risk_pct={stop} required={format(required, 'f')} k={k}"
    except (InvalidOperation, ValueError, TypeError):
        return False, "regime numeric conversion failed"
