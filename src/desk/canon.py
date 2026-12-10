"""Canonical JSON and Decimal helpers. The canonical form is the Registrar-Hub contract: sorted keys, no spaces, UTF-8."""
from __future__ import annotations

import hashlib
import json
import re
from decimal import ROUND_HALF_EVEN, Context, Decimal

from .errors import DeskError

CTX = Context(prec=40)
Q6 = Decimal("0.000001")
DEC_RE = re.compile(r"^-?\d{1,12}(\.\d{1,8})?\Z", re.ASCII)


def _refuse_float(o):
    if isinstance(o, float):
        raise DeskError("a float reached canonical JSON: money and percentages are decimal strings")
    if isinstance(o, dict):
        for v in o.values():
            _refuse_float(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            _refuse_float(v)


def canonical(obj) -> str:
    _refuse_float(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_obj(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dec(v, what: str) -> Decimal:
    """A decimal string of the Hub's shape (at most 12 integer and 8 fraction digits), else DeskError."""
    if not isinstance(v, str) or not DEC_RE.fullmatch(v):
        raise DeskError(f"{what} must be a decimal string")
    return Decimal(v)


def q6(x: Decimal) -> str:
    return format(x.quantize(Q6, rounding=ROUND_HALF_EVEN), "f")


def pct(numer: Decimal, denom: Decimal) -> Decimal:
    return CTX.divide(CTX.multiply(numer, Decimal(100)), denom)
