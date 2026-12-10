"""US equity sessions without a dependency: weekdays minus NYSE full-day holidays (computed). Early closes do not matter here.
Not verified against NYSE's own list, and ad-hoc closures (a national day of mourning, a storm) are unknown to it."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache


def _nth_weekday(y, m, weekday, n):
    d = date(y, m, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(y, m, weekday):
    d = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(y, month, day + 1)


def _observed(d):
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=None)
def holidays(year: int) -> frozenset:
    out = {
        _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3), _easter(year) - timedelta(days=2),
        _last_weekday(year, 5, 0), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4),
        _observed(date(year, 7, 4)), _observed(date(year, 12, 25)),
    }
    if year >= 2022:
        out.add(_observed(date(year, 6, 19)))
    ny = date(year, 1, 1)
    if ny.weekday() != 5:                  # Jan 1 on a Saturday is not observed on the Friday before (NYSE rule)
        out.add(_observed(ny))
    return frozenset(out)


def is_session(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def sessions_between(start: date, end: date) -> int:
    """Sessions in (start, end]: after `start`, up to and including `end`. 0 when end <= start."""
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        n += is_session(d)
    return n


def add_sessions(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        n -= is_session(d)
    return d
