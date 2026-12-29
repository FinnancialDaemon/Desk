"""desk.md section 11 item 6: one test per V1-V12 with a passing and a failing case; V12 and V10 specifics."""
import copy
from datetime import date

import pytest

from desk import snapshot as SN
from desk import validator as V
from fixtures import FakeSource, bars, draft, profile, snapshot

SNAP = snapshot()          # fixture carries a passing _VIX regime (V13 passes)
PROF = profile()


def rules(rep):
    return {r["rule"]: r["passed"] for r in rep["rules"]}


def test_good_draft_passes_every_rule_and_derives_numbers():
    rep = V.validate(draft(), SNAP, PROF)
    assert rep["valid"] is True and all(r["passed"] for r in rep["rules"])
    assert set(rules(rep)) == {f"V{i}" for i in range(1, 14)}
    hg = [{"horizon": "DAY/SHORT", "window_sessions": [1, 2, 3],
           "decides": False},
          {"horizon": "SWING", "window_sessions": [5, 10, 15],
           "decides": True}]
    want = {"expected_profit_pct": "8.000000", "max_risk_pct": "4.000000",
            "risk_reward": "2.000000", "horizon_sessions": 7,
            "reference_price": "100", "horizon_grades": hg}
    assert rep["derived"] == want
    assert rep["profile_hash"] == PROF.hash and rep["bars_as_of"] == "2026-03-02T21:00:00Z"


def test_dual_horizon_grades_and_short_wins_on_1_to_3_day_trades():
    """D85 + D-2026-12-26-21: two grades per idea; on a 1-3 day trade the
    DAY/SHORT grade decides, otherwise SWING."""
    from desk import calendar as cal
    t2 = cal.add_sessions(SNAP.plan_date, 2).isoformat()
    v1 = cal.add_sessions(SNAP.plan_date, 1).isoformat()
    d = draft(time_stop_date=t2, entry_valid_until=v1)
    rep = V.validate(d, SNAP, PROF)
    assert rep["valid"] and rep["derived"]["horizon_sessions"] == 2
    g = {x["horizon"]: x for x in rep["derived"]["horizon_grades"]}
    assert set(g) == {"DAY/SHORT", "SWING"}
    day = {"horizon": "DAY/SHORT", "window_sessions": [1, 2, 3],
           "decides": True}
    assert g["DAY/SHORT"] == day
    assert g["SWING"]["decides"] is False
    assert g["SWING"]["window_sessions"] == [5, 10, 15]
    t7 = cal.add_sessions(SNAP.plan_date, 7).isoformat()
    rep = V.validate(draft(time_stop_date=t7), SNAP, PROF)
    g = {x["horizon"]: x for x in rep["derived"]["horizon_grades"]}
    assert g["SWING"]["decides"] is True and g["DAY/SHORT"]["decides"] is False


def test_discard_draft_is_valid_without_derived():
    rep = V.validate({"decision": "DISCARD", "reasons": ["no setup"]}, SNAP, PROF)
    assert rep["valid"] and rep["derived"] is None


def test_no_profile_is_invalid_no_profile():
    rep = V.validate(draft(), SNAP, None)
    assert rep["valid"] is False and rep["rules"][0]["detail"] == "no_profile" and rep["profile_hash"] == "none"


def fail_cases():
    d = draft
    yield "V1", d(extra=1) | {}, None
    yield "V2", d(stop_price="100"), None
    yield "V2", d(target_price="100.5", entry_zone={"low": "99", "high": "101"}), None
    yield "V3", d(time_stop_date="2026-03-30"), None
    yield "V4", d(entry_valid_until="2026-03-10"), None
    yield "V5", d(entry_price="105", entry_zone={"low": "104", "high": "106"}, target_price="120", stop_price="100"), None
    yield "V6", d(stop_price="99.5", entry_zone={"low": "99.6", "high": "101"}), None            # 0.5% stop = 0.25 ATR (< 0.5)
    yield "V6", d(stop_price="90", target_price="130"), None                                       # 10% stop = 5 ATR (> 3)
    yield "V7", d(target_price="104"), None
    yield "V8", None, {"vol": "1000"}
    yield "V9", d(earnings_window="UNKNOWN") | {}, "earn_in"
    yield "V9", d(earnings_window="NONE"), "earn_in"
    yield "V9", d(earnings_window="CONTAINED"), "earn_out"
    yield "V9", d(earnings_window="NONE"), "earn_unknown"
    yield "V10", draft() | {"evidence": [{"ref": "https://evil.example/x"}]}, None
    yield "V11", None, {"kind": "future"}
    yield "V11", None, {"covered": False}
    yield "V12", draft() | {"risk_reward": "9"}, None


@pytest.mark.parametrize("rule,dr,world", list(fail_cases()))
def test_each_rule_fails_on_its_failing_case(rule, dr, world):
    kw = {}
    if world == "earn_in":
        kw["earnings"] = {"known": True, "date": "2026-03-09"}
    elif world == "earn_out":
        kw["earnings"] = {"known": True, "date": "2026-06-09"}
    elif world == "earn_unknown":
        kw["earnings"] = {"known": False, "date": None}
    elif isinstance(world, dict):
        if "vol" in world:
            kw["bars_rows"] = bars(vol=world["vol"])
        if "kind" in world:
            kw["kind"] = world["kind"]
        if "covered" in world:
            kw["covered"] = world["covered"]
    snap = snapshot(FakeSource(**kw))
    if dr is None:
        dr = draft()
    if rule == "V1":
        dr = draft(); dr["plan"]["extra"] = 1
    rep = V.validate(dr, snap, PROF)
    assert rep["valid"] is False
    assert rules(rep).get(rule) is False, rep["rules"]


def test_each_rule_passes_on_its_passing_case_at_the_boundary():
    # V3 boundary: exactly 15 sessions after the plan date
    from desk import calendar as cal
    t15 = cal.add_sessions(SNAP.plan_date, 15).isoformat()
    rep = V.validate(draft(time_stop_date=t15), SNAP, PROF)
    assert rules(rep)["V3"] is True
    t16 = cal.add_sessions(SNAP.plan_date, 16).isoformat()
    assert rules(V.validate(draft(time_stop_date=t16), SNAP, PROF))["V3"] is False
    # V4 boundary: 3 sessions
    assert rules(V.validate(draft(entry_valid_until="2026-03-05"), SNAP, PROF))["V4"] is True
    # V9 earnings contained with the right flag, and UNKNOWN carried when unknown
    s = snapshot(FakeSource(earnings={"known": True, "date": "2026-03-09"}))
    assert rules(V.validate(draft(earnings_window="CONTAINED"), s, PROF))["V9"] is True
    s = snapshot(FakeSource(earnings={"known": False, "date": None}))
    assert rules(V.validate(draft(earnings_window="UNKNOWN"), s, PROF))["V9"] is True


def test_v12_any_derived_name_anywhere_fails_even_nested():
    names = ("expected_profit_pct", "max_risk_pct", "risk_reward",
             "horizon_sessions", "reference_price", "bars_as_of",
             "horizon_grades")
    for name in names:
        d = draft()
        d["plan"][name] = "1"
        rep = V.validate(d, SNAP, PROF)
        assert rules(rep) == {"V12": False}, name
        d = draft(); d["evidence"][0][name] = "1"
        assert rules(V.validate(d, SNAP, PROF)) == {"V12": False}


def test_v10_invented_url_fails_but_a_served_one_passes():
    d = draft(); d["evidence"] = [{"ref": "https://server/v1/news/XYZ"}, {"ref": "https://server/v1/bars/XYZ"}]
    assert rules(V.validate(d, SNAP, PROF))["V10"] is True
    d["evidence"].append({"ref": "https://server/v1/bars/INVENTED"})
    assert rules(V.validate(d, SNAP, PROF))["V10"] is False


def test_v1_failures_stop_evaluation_and_a_float_in_text_form_never_validates():
    for bad in ({"decision": "PROPOSE", "reasons": ["x"]}, {"decision": "MAYBE", "reasons": []}, {"reasons": []},
                {"decision": "DISCARD", "reasons": ["x" * 601]}, {"decision": "DISCARD", "reasons": ["a\x00b"]},
                {"decision": "DISCARD", "reasons": ["ok"], "unknown": 1}):
        rep = V.validate(bad, SNAP, PROF)
        assert rep["valid"] is False and list(rules(rep)) == ["V12", "V1"]
    d = draft(); d["plan"]["entry_price"] = 100.5
    assert V.validate(d, SNAP, PROF)["valid"] is False
    d = draft(); d["plan"]["ticker"] = "OTHER"
    assert V.validate(d, SNAP, PROF)["valid"] is False


def test_validator_does_not_mutate_its_input_and_details_are_numeric_only():
    d = draft()
    before = copy.deepcopy(d)
    rep = V.validate(d, SNAP, PROF)
    assert d == before
    assert all("model text" not in r["detail"] and "momentum" not in r["detail"] for r in rep["rules"])


def test_derived_uses_decimal_not_float():
    d = draft(entry_price="33.33", entry_zone={"low": "33", "high": "34"}, stop_price="30", target_price="40", time_stop_date="2026-03-11")
    out = V.derive(d["plan"], SNAP, SNAP.plan_date)
    assert out["risk_reward"] == "2.003003" and out["max_risk_pct"] == "9.990999"


def _regime_snap(percentile, as_of_days_ago=0):
    """Snapshot carrying a _VIX regime block (FakeSource bars: close 100,
    ATR 2%). age is recomputed from as_of against date.today()."""
    from datetime import date, timedelta
    snap = snapshot()
    as_of = date.today() - timedelta(days=as_of_days_ago)
    regime = {"symbol": "_VIX", "close": "20", "change_1d_pct": "1.0",
              "percentile": str(percentile), "lookback": 20,
              "as_of": as_of.isoformat() + "T21:00:00Z", "age_days": as_of_days_ago}
    return SN.with_regime(snap, regime)


def test_v13_regime_percentile_at_or_below_cutoff_passes():
    """Percentile 80 <= cutoff 80 => pass (stop not consulted)."""
    rep = V.validate(draft(), _regime_snap(80), PROF)
    assert rules(rep)["V13"] is True, rep["rules"]


def test_v13_regime_percentile_above_cutoff_stop_meets_k_atr_passes():
    """Percentile 99 > cutoff 80; stop 96 => max_risk 4% = 2*ATR(2%) => pass."""
    rep = V.validate(draft(stop_price="96"), _regime_snap(99), PROF)
    assert rules(rep)["V13"] is True, rep["rules"]


def test_v13_regime_percentile_above_cutoff_stop_too_small_fails():
    """Percentile 99 > cutoff 80; stop 98 => max_risk 2% < 2*ATR(4%) => fail."""
    rep = V.validate(draft(stop_price="98"), _regime_snap(99), PROF)
    assert rules(rep)["V13"] is False, rep["rules"]


def test_v13_regime_stale_as_of_fails():
    """age 5 > max_stale_days 2 => fail with 'regime stale'."""
    rep = V.validate(draft(stop_price="90"), _regime_snap(99, as_of_days_ago=5), PROF)
    assert rules(rep)["V13"] is False, rep["rules"]
    assert "regime stale" in rep["rules"][-1]["detail"], rep["rules"]


def test_v13_regime_missing_keys_fails():
    """Profile raw lacking the four VIX keys => _regime_pass fails with
    'missing ...' (parse() requires every key, so this branch is exercised
    directly rather than through a loaded profile)."""
    class Stub:
        def __init__(self, regime=None):
            self.regime = regime
    prof = type("P", (), {"raw": {}})()
    snap = Stub(regime={"symbol": "_VIX", "percentile": "99", "lookback": 20})
    ok, det = V._regime_pass(snap, prof, {})
    assert ok is False and det.startswith("missing "), (ok, det)


def test_regime_block_sparse_history_returns_none():
    """Fewer than `lookback` bars => None (fail-closed: sparse history
    must not bypass the high-vol gate)."""
    class Src:
        def bars(self, symbol, n):
            return [{"date": "2026-03-02", "close": "20"}]
    assert SN.regime_block(Src(), "_VIX", 20) is None


def test_regime_block_exact_lookback_width():
    """Percentile is computed over exactly `lookback` closes (not the
    lookback+1 fetched for the 1d change). 21 bars fetched, lookback=20:
    window = closes 2..21, last=21, rank=19, percentile=95."""
    class Src:
        def bars(self, symbol, n):
            return [{"date": f"2026-03-{i:02d}", "close": str(i)}
                    for i in range(1, 22)]
    out = SN.regime_block(Src(), "_VIX", 20)
    assert out is not None and out["percentile"] == "95", out


def test_v13_future_as_of_fails():
    """as_of in the future (age < 0) fails V13 fail-closed."""
    rep = V.validate(draft(), _regime_snap(99, as_of_days_ago=-1), PROF)
    assert rules(rep)["V13"] is False, rep["rules"]
    assert "future" in rep["rules"][-1]["detail"], rep["rules"]


def test_v13_malformed_decimal_fails():
    """A non-numeric percentile/cutoff fails V13 instead of raising."""
    class Stub:
        def __init__(self, regime=None):
            self.regime = regime
    raw = {"vix_percentile_cutoff": "not_a_decimal",
           "vix_atr_multiple_k": "2.0",
           "vix_lookback_sessions": 20, "vix_max_stale_days": 2}
    prof = type("P", (), {"raw": raw})()
    snap = Stub(regime={"symbol": "_VIX", "percentile": "also_bad",
                        "lookback": 20,
                        "as_of": date.today().isoformat() + "T21:00:00Z"})
    ok, det = V._regime_pass(snap, prof, {})
    assert ok is False, (ok, det)
