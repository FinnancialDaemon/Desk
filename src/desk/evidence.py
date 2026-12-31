"""The HTTP evidence reader (IF-S21, IF-S23, IF-S30): the real EvidenceSource over S2 (DataFeeder), S3 (NewsFeeder), S5 (Screener) and
S13 (Registrar-Hub read API). GET only, over stdlib http.client; one bearer token per service, read from a mode-600 file at the moment
of each call and never kept in an error, a log or the `served` ledger; redirects are refused, never followed; every body has a byte
cap; JSON is parsed with Decimal (no float reaches a price); outside text (news, thesis text of other authors) comes back marked
`untrusted: true` and length-capped. Any failure but a 404 is a FeederError (the run ends complete=false)."""
from __future__ import annotations

import http.client
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote as _q, urlsplit

from .settings import _abs_path_ok, _url_ok
from .creds import Credential, load_credential
from .errors import ConfigError, FeederError, NotFound
from .validator import HORIZON_CLASSES

SERVICES = ("df", "nf", "sc", "hub")
# _VIX allowed (regime symbol); one optional leading underscore only
SYMBOL_RE = re.compile(r"^_?[A-Z][A-Z0-9.\-]{0,9}\Z")
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 10
NEWS_ITEMS, NEWS_TITLE, NEWS_TEXT = 20, 500, 2000
THESES_MAX, THESIS_TEXT = 50, 600
EARNINGS_DAYS = 120
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def load_token_file(path: Path) -> Credential:
    return load_credential(path)


def _text(v, cap: int) -> str:
    return _CTRL.sub(" ", str(v if v is not None else ""))[:cap]


def _num(v) -> str:
    if isinstance(v, bool) or not isinstance(v, (Decimal, int)):
        raise FeederError("unexpected data from a service")
    return format(Decimal(v), "f")


def _untrusted_tree(v, depth=0):
    """Length-cap every string of a foreign structure."""
    if isinstance(v, str):
        return _text(v, THESIS_TEXT)
    if isinstance(v, dict) and depth < 4:
        return {str(k)[:64]: _untrusted_tree(x, depth + 1) for k, x in list(v.items())[:40]}
    if isinstance(v, list) and depth < 4:
        return [_untrusted_tree(x, depth + 1) for x in v[:40]]
    if isinstance(v, Decimal):
        return format(v, "f")
    return v if isinstance(v, (int, bool)) or v is None else None


FEEDER_SERVICE = {"DataFeeder": "df", "NewsFeeder": "nf", "Screener": "sc", "Registrar-Hub": "hub"}


def from_settings(st) -> "HttpEvidenceSource":
    """The reader from `feeder_url.<name>` and `feeder_token_file.<name>`. Unset or unusable (missing, not a regular file, not mode 600,
    empty, more than one token) is a refusal that names the key; the file is read again at each call, never kept."""
    from .errors import Refused
    endpoints, files = {}, {}
    for name, svc in FEEDER_SERVICE.items():
        url = st.get(f"feeder_url.{name}")
        if not url:
            raise Refused(f"missing_setting:feeder_url.{name}", f"setting feeder_url.{name} is unset")
        if not _url_ok(url, True):
            raise ConfigError(f"feeder_url.{name} must be an https URL (http only for loopback): a token never travels in the clear")
        key = f"feeder_token_file.{name}"
        path = st.get(key)
        if not path:
            raise Refused(f"missing_setting:{key}", f"setting {key} is unset (the owner's choice; no default path)")
        if not _abs_path_ok(path):
            raise Refused(f"bad_token_file:{key}", f"{key}: must be an absolute path (not the root, no ..)")
        try:
            secret = load_token_file(Path(path)).reveal()
        except ConfigError as e:
            raise Refused(f"bad_token_file:{key}", f"{key}: {e.reason}") from None
        except (OSError, UnicodeDecodeError):
            raise Refused(f"bad_token_file:{key}", f"{key}: the file cannot be read") from None
        if len(secret.split()) != 1:
            raise Refused(f"bad_token_file:{key}", f"{key}: the file must hold exactly one token")
        endpoints[svc], files[svc] = url, path
    return HttpEvidenceSource(endpoints, files)


class HttpEvidenceSource:
    def __init__(self, endpoints: dict, token_files: dict, *, max_bytes: int = MAX_BYTES, timeout: float = TIMEOUT, today=None):
        if set(endpoints) != set(SERVICES):
            raise ConfigError("endpoints are needed for exactly: " + ", ".join(SERVICES))
        self._ep = {k: self._parse(k, endpoints[k]) for k in SERVICES}
        self._tok = {k: Path(token_files[k]) for k in SERVICES if k in token_files}
        self.max_bytes, self.timeout = max_bytes, timeout
        self._today = today or (lambda: datetime.now(timezone.utc).date())
        self.served: set = set()
        self._profile = None

    @staticmethod
    def _parse(name, url):
        u = urlsplit(str(url))
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
            raise ConfigError(f"endpoint {name}: need http(s)://host[:port] with no credentials, path or query")
        return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80), f"{u.scheme}://{u.netloc}"

    # ---- transport ---------------------------------------------------------------------------------------------------------
    def _get(self, svc: str, path: str, query: str = "", *, auth: bool = True, record: bool = True):
        scheme, host, port, base = self._ep[svc]
        headers = {"Accept": "application/json", "Connection": "close"}
        if auth:
            if svc not in self._tok:
                raise ConfigError(f"no token file for service {svc}")
            headers["Authorization"] = "Bearer " + load_token_file(self._tok[svc]).reveal()
        conn = (http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection)(host, port, timeout=self.timeout)
        try:
            conn.request("GET", path + (("?" + query) if query else ""), headers=headers)
            r = conn.getresponse()
            status = r.status
            body = r.read(self.max_bytes + 1)
        except (OSError, http.client.HTTPException):
            raise FeederError("a data service is unreachable") from None
        finally:
            conn.close()
        if status == 404:
            raise NotFound(path)
        if status != 200:                       # includes every 3xx: redirects are never followed
            raise FeederError(f"a data service answered {status}")
        if len(body) > self.max_bytes:
            raise FeederError("a data service answer is over the size cap")
        try:
            data = json.loads(body, parse_float=Decimal, parse_int=Decimal)
        except ValueError:
            raise FeederError("a data service sent malformed JSON") from None
        if not isinstance(data, dict):
            raise FeederError("a data service sent an unexpected shape")
        if record:
            self.served.add(base + path)
            if query:
                self.served.add(f"{base}{path}?{query}")
        return data

    @staticmethod
    def _sym(symbol):
        if not isinstance(symbol, str) or not SYMBOL_RE.fullmatch(symbol):
            raise NotFound("bad symbol")
        return symbol

    @staticmethod
    def _list(data, key):
        v = data.get(key)
        if not isinstance(v, list):
            raise FeederError("a data service sent an unexpected shape")
        return v

    # ---- EvidenceSource ----------------------------------------------------------------------------------------------------
    def bars(self, symbol, n):
        s = self._sym(symbol)
        rows = self._list(self._get("df", f"/v1/bars/{_q(s)}", f"limit={int(n)}"), "bars")
        out = []
        for r in rows:
            if not isinstance(r, dict) or not isinstance(r.get("ts"), str):
                raise FeederError("a bar is malformed")
            out.append({"date": r["ts"], **{k: _num(r.get(k)) for k in ("open", "high", "low", "close", "volume")}})
        return out

    def quote(self, symbol):
        s = self._sym(symbol)
        try:
            q = self._get("df", f"/v1/quotes/{_q(s)}").get("quote")
        except NotFound:
            return None
        if not isinstance(q, dict) or q.get("price") is None:
            return None
        return {"price": _num(q["price"])}

    def earnings(self, symbol):
        s = self._sym(symbol)
        d0 = self._today()
        try:
            data = self._get("df", "/v1/earnings", f"symbol={_q(s)}&from={d0.isoformat()}&to={(d0 + timedelta(days=EARNINGS_DAYS)).isoformat()}")
        except NotFound:
            return {"known": False, "date": None}
        nd = data.get("next_report_date")
        if isinstance(nd, str) and data.get("next_report_confirmed") is True:
            try:
                date.fromisoformat(nd)
            except ValueError:
                raise FeederError("an earnings report date is malformed") from None
            return {"known": True, "date": nd}
        return {"known": False, "date": None}       # unconfirmed or none stored: not relied on

    def adjustments(self, symbol):
        s = self._sym(symbol)
        rows = self._list(self._get("df", "/v1/adjustments", f"symbol={_q(s)}&limit=50"), "adjustments")
        return [{k: (_num(v) if isinstance(v, (Decimal, int)) and not isinstance(v, bool) else _text(v, 64))
                 for k, v in r.items() if k in ("symbol", "detected_at", "ratio", "old_close", "new_close")} for r in rows if isinstance(r, dict)]

    def news(self, symbol):
        s = self._sym(symbol)
        rows = self._list(self._get("nf", f"/v1/tickers/{_q(s)}/news", f"limit={NEWS_ITEMS}"), "items")
        return [
            {
                "title": _text(r.get("title"), NEWS_TITLE),
                "text": _text(r.get("body"), NEWS_TEXT),
                "published_at": _text(r.get("published_at"), 40),
                "untrusted": True,
            }
            for r in rows[:NEWS_ITEMS] if isinstance(r, dict)
        ]

    def ideas(self):
        """D85: Screener ideas of BOTH horizon classes (DAY/SHORT 1-3
        sessions and SWING 5/10/15), each row tagged with its class. One
        unfiltered read: the Screener tags every row itself, and asking for
        a horizon value it does not serve must not fail the whole pool."""
        rows = self._list(self._get("sc", "/v1/ideas", "limit=200"), "ideas")
        out = []
        for r in rows:
            ok = isinstance(r, dict) and "idea_id" in r and "ticker" in r
            if not ok or r.get("horizon_class") not in HORIZON_CLASSES:
                continue
            out.append({"idea_id": str(r["idea_id"]),
                        "symbol": str(r["ticker"]),
                        "horizon": r["horizon_class"]})
        return out

    def theses(self) -> list[dict]:
        """S13 public thesis summaries (what is already published). Text of other authors: marked untrusted."""
        rows = self._list(self._get("hub", "/v1/theses", f"limit={THESES_MAX}"), "theses")
        return [{**_untrusted_tree(r), "untrusted": True} for r in rows[:THESES_MAX] if isinstance(r, dict)]

    def _active_body(self) -> dict:
        if self._profile is None:
            for p in self._list(self._get("sc", "/v1/profiles"), "profiles"):
                if isinstance(p, dict) and p.get("active") is True and isinstance(p.get("body"), dict):
                    self._profile = p["body"]
                    break
            else:
                raise FeederError("the Screener has no active profile")
        return self._profile

    def _universe(self) -> set:
        out = set()
        for pipe in (self._active_body().get("pipelines") or {}).values():
            if isinstance(pipe, dict) and pipe.get("enabled") is True and isinstance(pipe.get("universe_list"), str):
                name = pipe["universe_list"]
                if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", name):
                    raise FeederError("a universe list name is malformed")
                out.update(str(x) for x in self._list(self._get("df", f"/v1/lists/{_q(name)}"), "symbols"))
        return out

    def in_universe(self, symbol):
        return self._sym(symbol) in self._universe()

    def _asset_class(self, symbol) -> str | None:
        rows = self._list(self._get("sc", "/v1/ideas", f"ticker={_q(symbol)}&limit=1"), "ideas")
        ac = rows[0].get("asset_class") if rows and isinstance(rows[0], dict) else None
        return ac if ac in ("STOCK", "ETF") else None

    def instrument(self, symbol):
        s = self._sym(symbol)
        covered = s in self._universe()
        ac = self._asset_class(s)
        # UNVERIFIED fallback: with no idea for the symbol the asset class is unknown; a covered symbol is labelled "stock"
        # (V11 treats stock and etf alike). Futures never match SYMBOL_RE, so none is ever labelled.
        return {"kind": ac.lower() if ac else ("stock" if covered else "unknown"), "covered": covered}

    def benchmark_for(self, symbol):
        body = self._active_body()
        ac = self._asset_class(self._sym(symbol)) or "STOCK"
        bm = ((body.get("grade") or {}).get("benchmarks") or {}).get(ac) or (body.get("eod") or {}).get("benchmark")
        if not isinstance(bm, str) or not SYMBOL_RE.fullmatch(bm):
            raise FeederError("the active profile names no benchmark")
        return bm

    def health(self) -> dict:
        out = {}
        for k in SERVICES:
            try:
                out[k] = self._get(k, "/v1/health", auth=False, record=False) is not None
            except (FeederError, NotFound):
                out[k] = False
        return out
