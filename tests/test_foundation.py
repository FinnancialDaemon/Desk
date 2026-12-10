from datetime import date

import pytest

from desk import calendar as cal
from desk import canon
from desk.errors import DeskError


def test_canonical_json_and_hash_are_stable():
    a = {"b": 1, "a": ["x", {"d": "1", "c": "2"}]}
    assert canon.canonical(a) == '{"a":["x",{"c":"2","d":"1"}],"b":1}'
    assert canon.sha256_obj(a) == canon.sha256_obj({"a": ["x", {"c": "2", "d": "1"}], "b": 1})


def test_canonical_refuses_float():
    with pytest.raises(DeskError):
        canon.canonical({"x": 1.5})


def test_decimal_string_roundtrip_and_regex_matches_hub_contract():
    assert canon.dec("12.50", "x") == canon.Decimal("12.50")
    for bad in ("1e3", "1.", ".5", "abc", "1.123456789", "1234567890123", 5, 1.5, None):
        with pytest.raises(DeskError):
            canon.dec(bad, "x")


def test_holidays_2026():
    h = cal.holidays(2026)
    assert date(2026, 4, 3) in h          # Good Friday
    assert date(2026, 1, 1) in h and date(2026, 1, 19) in h and date(2026, 2, 16) in h
    assert date(2026, 5, 25) in h and date(2026, 6, 19) in h and date(2026, 9, 7) in h
    assert date(2026, 11, 26) in h and date(2026, 12, 25) in h
    assert date(2026, 7, 3) in h          # July 4 is a Saturday: observed Friday
    assert date(2027, 12, 31) not in cal.holidays(2027)   # Jan 1 2028 is a Saturday: no Friday closure
    assert date(2023, 1, 2) in cal.holidays(2023)         # Jan 1 2023 is a Sunday: observed Monday


def test_is_session_and_counting():
    assert cal.is_session(date(2026, 3, 2)) and not cal.is_session(date(2026, 3, 1)) and not cal.is_session(date(2026, 4, 3))
    # sessions after 2026-03-02 up to and including 2026-03-11: 3,4,5,6,9,10,11
    assert cal.sessions_between(date(2026, 3, 2), date(2026, 3, 11)) == 7
    assert cal.sessions_between(date(2026, 4, 2), date(2026, 4, 6)) == 1      # Good Friday skipped
    assert cal.add_sessions(date(2026, 3, 2), 7) == date(2026, 3, 11)
    assert cal.sessions_between(date(2026, 3, 5), date(2026, 3, 2)) == 0
