"""Shared builders: a profile, a snapshot with flat bars (ATR 2%, last close 100), a good draft, a fake EvidenceSource."""
import copy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from desk import calendar as cal
from desk import profile as P
from desk import snapshot as SN

PROFILE_RAW = {"text_max_chars": 600, "list_max_items": 8, "max_entry_valid_sessions": 3, "max_entry_dist_pct": "2.5", "stop_atr_min": "0.5",
               "stop_atr_max": "3", "min_risk_reward": "1.5", "min_avg_dollar_volume": "5000000",
               "vix_lookback_sessions": 20, "vix_max_stale_days": 2,
               "vix_percentile_cutoff": "80", "vix_atr_multiple_k": "2.0"}
PLAN_DATE = date(2026, 3, 2)          # a Monday: the last bar's date


def profile():
    return P.parse(PROFILE_RAW)


def session_dates(end=PLAN_DATE, n=40):
    out, d = [], end
    while len(out) < n:
        if cal.is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return list(reversed(out))


def bars(n=40, close="100", high="101", low="99", vol="1000000"):
    return [{"date": d.isoformat(), "open": close, "high": high, "low": low, "close": close, "volume": vol} for d in session_dates(n=n)]


def _vix_bars(n=40, close="20", high="21", low="19", vol="100000000"):
    """Recent daily _VIX bars ending today, so the regime block is fresh
    (age 0) in test environments that don't run a real DataFeeder."""
    from datetime import date, timedelta
    out, d = [], date.today()
    while len(out) < n:
        if cal.is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return [{"date": dd.isoformat(), "open": close, "high": high, "low": low, "close": close, "volume": vol} for dd in reversed(out)]


class FakeSource:
    """An EvidenceSource with no network. `served` records the URLs the way the real reader must.
    `_VIX` is always served with fresh bars so the Desk's V13 regime rule has data to judge."""

    def __init__(self, symbols=("XYZ", "_VIX"), news=None, earnings=None, ideas=None, bars_rows=None, fail=None, kind="stock", covered=True):
        self.symbols, self.served, self.fail = set(symbols), set(), fail or {}
        self._news = news or [{"title": "Quarterly results", "text": "Revenue grew."}]
        self._earn = earnings or {"known": True, "date": None}
        self._ideas = ideas if ideas is not None else [{"idea_id": "i1", "symbol": "XYZ"}]
        self._bars, self.kind, self.covered = bars_rows, kind, covered
        self.calls = []

    def _rec(self, what, symbol):
        self.calls.append((what, symbol))
        if what in self.fail:
            raise self.fail[what]
        if symbol not in self.symbols:
            from desk.errors import NotFound
            raise NotFound(symbol)
        self.served.add(f"https://server/v1/{what}/{symbol}")

    def instrument(self, s):
        self._rec("instrument", s); return {"kind": self.kind, "covered": self.covered}

    def bars(self, s, n):
        if s == "_VIX":
            return _vix_bars(n)
        self._rec("bars", s)
        return copy.deepcopy(self._bars if self._bars is not None else bars())

    def quote(self, s):
        self._rec("quote", s); return {"price": "100"}

    def earnings(self, s):
        self._rec("earnings", s); return self._earn

    def adjustments(self, s):
        self._rec("adjustments", s); return []

    def news(self, s):
        self._rec("news", s); return copy.deepcopy(self._news)

    def benchmark_for(self, s):
        return "SPY"

    def ideas(self):
        self.calls.append(("ideas", None))
        if "ideas" in self.fail:
            raise self.fail["ideas"]
        return copy.deepcopy(self._ideas)

    def in_universe(self, s):
        return s in self.symbols


def _passing_regime():
    """A fresh _VIX regime below the cutoff (percentile 50 <= 80) so V13
    (fail-closed) passes on the default fixture snapshot."""
    from datetime import date, datetime, timezone
    today = date.today()
    return {"symbol": "_VIX", "close": "20", "change_1d_pct": "1.0",
            "percentile": "50", "lookback": 20,
            "as_of": datetime(today.year, today.month, today.day,
                              21, 0, 0, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "age_days": 0}


def snapshot(source=None, symbol="XYZ"):
    src = source or FakeSource()
    snap = SN.build(src, symbol)
    snap = SN.with_regime(snap, _passing_regime())
    return SN.with_served(snap, src.served)


GOOD_PLAN = {"ticker": "XYZ", "entry_price": "100", "entry_zone": {"low": "99", "high": "101"}, "entry_valid_until": "2026-03-05",
             "stop_price": "96", "target_price": "108", "time_stop_date": "2026-03-11", "earnings_window": "NONE",
             "invalidation": "close below 96", "rationale": "model text"}


def draft(**plan_over):
    plan = {**GOOD_PLAN, **plan_over}
    return {"decision": "PROPOSE", "reasons": ["momentum"], "plan": plan, "catalysts": ["c"], "risks": ["r"],
            "evidence": [{"ref": "https://server/v1/bars/XYZ", "note": "bars"}]}
