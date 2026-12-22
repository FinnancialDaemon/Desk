"""The frozen evidence snapshot (IF-S30) and the numbers code computes from it. The model never supplies a derived field.

`Snapshot` is built by the run job (never by a model) from an EvidenceSource; `served` is the ledger of Server URLs read in this
run (snapshot reads and Toolkit reads); V10 accepts an evidence reference only if it is in that ledger."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Protocol

from .canon import CTX, dec
from .errors import DeskError

ATR_N = 15
ADV_N = 20


class EvidenceSource(Protocol):
    """Read-only reads of S2, S3, S5, S13. Each method records the URL it served in `served`. A 404 raises errors.NotFound; any other
    failure raises errors.FeederError (the run ends complete=false)."""
    served: set

    def instrument(self, symbol: str) -> dict: ...                  # {"kind": "stock"|"etf"|"future"|..., "covered": bool}
    def bars(self, symbol: str, n: int) -> list[dict]: ...          # [{"date","open","high","low","close","volume"}] oldest first, strings
    def quote(self, symbol: str) -> dict | None: ...                # {"price": "..."}
    def earnings(self, symbol: str) -> dict: ...                    # {"known": bool, "date": "YYYY-MM-DD"|None}
    def adjustments(self, symbol: str) -> list[dict]: ...
    def news(self, symbol: str) -> list[dict]: ...                  # [{"title","text","published_at"}] untrusted text
    def benchmark_for(self, symbol: str) -> str: ...
    def ideas(self) -> list[dict]: ...                              # Screener GET /v1/ideas: [{"idea_id","symbol"}], newest first
    def in_universe(self, symbol: str) -> bool: ...


@dataclass(frozen=True)
class Snapshot:
    symbol: str
    benchmark: str
    bars: tuple                  # of dicts with Decimal fields and a date
    bars_as_of: datetime
    instrument: dict
    earnings_known: bool
    earnings_date: date | None
    quote: Decimal | None
    adjustments: tuple
    news: tuple
    served: frozenset = field(default_factory=frozenset)

    @property
    def last_bar_date(self) -> date:
        return self.bars[-1]["date"]

    @property
    def plan_date(self) -> date:
        return self.last_bar_date

    @property
    def reference_price(self) -> Decimal:
        return self.bars[-1]["close"]

    def atr_pct_15(self) -> Decimal | None:
        b = self.bars
        if len(b) < ATR_N + 1:
            return None
        trs = []
        for prev, cur in zip(b[-ATR_N - 1:-1], b[-ATR_N:]):
            trs.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]), abs(cur["low"] - prev["close"])))
        atr = CTX.divide(sum(trs, Decimal(0)), Decimal(ATR_N))
        return CTX.divide(CTX.multiply(atr, Decimal(100)), b[-1]["close"])

    def avg_dollar_volume(self) -> Decimal | None:
        b = self.bars[-ADV_N:]
        if len(b) < ADV_N:
            return None
        return CTX.divide(sum((x["close"] * x["volume"] for x in b), Decimal(0)), Decimal(len(b)))

    def record(self) -> dict:
        """What the run record keeps of the evidence: numbers and URLs, no news text."""
        return {"symbol": self.symbol, "bars_as_of": self.bars_as_of.strftime("%Y-%m-%dT%H:%M:%SZ"), "bars": len(self.bars),
                "reference_price": str(self.reference_price), "served": sorted(self.served)}


def _d(v, what):
    return dec(v, what)


def build(source: EvidenceSource, symbol: str, bars_n: int = 60) -> Snapshot:
    """Freeze the evidence for `symbol`. Raises NotFound or FeederError from the source; DeskError for malformed data."""
    inst = source.instrument(symbol)
    raw = source.bars(symbol, bars_n)
    if not raw:
        raise DeskError("no bars")
    bars = []
    for r in raw:
        try:
            d = date.fromisoformat(r["date"])
        except (KeyError, ValueError, TypeError):
            raise DeskError("a bar has no valid date") from None
        bars.append({"date": d, "open": _d(r["open"], "open"), "high": _d(r["high"], "high"), "low": _d(r["low"], "low"),
                     "close": _d(r["close"], "close"), "volume": _d(r["volume"], "volume")})
    if any(a["date"] >= b["date"] for a, b in zip(bars, bars[1:])):
        raise DeskError("bars are not strictly ascending by date")
    q = source.quote(symbol)
    e = source.earnings(symbol)
    ed = None
    if e.get("known") and e.get("date"):
        ed = date.fromisoformat(e["date"])
    last = bars[-1]["date"]
    return Snapshot(
        symbol=symbol, benchmark=source.benchmark_for(symbol), bars=tuple(bars),
        bars_as_of=datetime(last.year, last.month, last.day, 21, 0, 0, tzinfo=timezone.utc),
        instrument=dict(inst), earnings_known=bool(e.get("known")), earnings_date=ed,
        quote=_d(q["price"], "quote") if q else None, adjustments=tuple(source.adjustments(symbol)),
        news=tuple(
            {
                "title": str(n.get("title", "")),
                "text": str(n.get("text", "")),
                "published_at": str(n.get("published_at", "")),
            }
            for n in source.news(symbol)
        ),
    )


def with_served(snap: Snapshot, served) -> Snapshot:
    from dataclasses import replace
    return replace(snap, served=frozenset(served))
