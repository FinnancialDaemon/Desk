"""The Validator profile: the owner's thresholds (desk.md section 7). No defaults. Versioned by content hash; stored in
<home>/profiles/<hash>.json; the active one is named in <home>/profiles/ACTIVE. V3 (15 sessions) is fixed by the blueprint."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .canon import DEC_RE, sha256_obj
from .errors import ConfigError

INTS = {"text_max_chars": 1, "list_max_items": 1, "max_entry_valid_sessions": 1,
        "vix_lookback_sessions": 1, "vix_max_stale_days": 1}
DECS = {"max_entry_dist_pct", "stop_atr_min", "stop_atr_max", "min_risk_reward",
        "min_avg_dollar_volume", "vix_percentile_cutoff", "vix_atr_multiple_k"}
MAX_TIME_STOP_SESSIONS = 15


@dataclass(frozen=True)
class Profile:
    hash: str
    raw: dict
    text_max_chars: int
    list_max_items: int
    max_entry_valid_sessions: int
    max_entry_dist_pct: Decimal
    stop_atr_min: Decimal
    stop_atr_max: Decimal
    min_risk_reward: Decimal
    min_avg_dollar_volume: Decimal
    vix_lookback_sessions: int
    vix_max_stale_days: int
    vix_percentile_cutoff: Decimal
    vix_atr_multiple_k: Decimal


def parse(d: dict) -> Profile:
    if not isinstance(d, dict):
        raise ConfigError("a profile is an object")
    missing = [k for k in [*INTS, *sorted(DECS)] if k not in d]
    extra = [k for k in d if k not in INTS and k not in DECS]
    if missing or extra:
        raise ConfigError(f"profile: missing {missing}, unknown {extra} (every threshold is the owner's; no defaults)")
    out: dict = {}
    for k, lo in INTS.items():
        v = d[k]
        if isinstance(v, bool) or not isinstance(v, int) or v < lo:
            raise ConfigError(f"{k} must be an integer >= {lo}")
        out[k] = v
    for k in DECS:
        v = d[k]
        if not isinstance(v, str) or not DEC_RE.fullmatch(v) or Decimal(v) < 0:
            raise ConfigError(f"{k} must be a non-negative decimal string")
        out[k] = Decimal(v)
    if out["stop_atr_min"] > out["stop_atr_max"]:
        raise ConfigError("stop_atr_min must not exceed stop_atr_max")
    return Profile(hash=sha256_obj(d), raw=dict(d), **out)


def _dir(home: Path) -> Path:
    return Path(home) / "profiles"


def save(home: Path, d: dict) -> str:
    p = parse(d)
    _dir(home).mkdir(parents=True, exist_ok=True)
    f = _dir(home) / f"{p.hash}.json"
    if not f.exists():
        f.write_text(json.dumps(d, sort_keys=True, indent=1))
    return p.hash


def use(home: Path, h: str) -> None:
    f = _dir(home) / f"{h}.json"
    if not f.exists():
        raise ConfigError("no such profile")
    tmp = _dir(home) / "ACTIVE.tmp"
    tmp.write_text(h)
    os.replace(tmp, _dir(home) / "ACTIVE")


def load(home: Path, h: str) -> Profile:
    f = _dir(home) / f"{h}.json"
    if not f.exists():
        raise ConfigError("no such profile")
    p = parse(json.loads(f.read_text()))
    if p.hash != h:
        raise ConfigError("the stored profile does not match its hash (edited after saving)")
    return p


def active(home: Path) -> Profile | None:
    f = _dir(home) / "ACTIVE"
    return load(home, f.read_text().strip()) if f.exists() else None


def list_hashes(home: Path) -> list[str]:
    return sorted(p.stem for p in _dir(home).glob("*.json")) if _dir(home).exists() else []
