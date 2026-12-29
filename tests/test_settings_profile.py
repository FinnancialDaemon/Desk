import json
import os
import stat
from decimal import Decimal

import pytest

from desk import profile as P
from desk import settings as S
from desk.errors import ConfigError, Refused

FULL = {"quota_per_user": 3, "quota_window_hours": 24, "analyst_vendor": "va", "counsel_vendor": "vb", "max_candidates_system": 4,
        "max_candidates_submission": 2, "revision_rounds_max": 2, "per_call_max_cost": "1.5", "per_run_cap": "20",
        "cap.system.va": "10", "cap.system.vb": "10", "cap.submission.va": "5", "cap.submission.vb": "5"}


def fill(st, skip=()):
    for k, v in FULL.items():
        if k not in skip:
            st.set(k, v)


def test_settings_unset_means_refusal_naming_the_setting(tmp_path):
    st = S.Settings(tmp_path)
    with pytest.raises(Refused) as e:
        st.require_run()
    assert e.value.stop_reason.startswith("missing_setting:")
    fill(st)
    st.require_run()
    for k in FULL:
        s2 = S.Settings(tmp_path / k)
        fill(s2, skip=(k,))
        with pytest.raises(Refused) as e:
            s2.require_run()
        assert e.value.stop_reason == f"missing_setting:{k}"


def test_settings_validate_types_and_refuse_floats_and_unknown(tmp_path):
    st = S.Settings(tmp_path)
    for k, v in [("nope", 1), ("quota_per_user", 1.5), ("quota_per_user", -1), ("per_run_cap", 5.0), ("per_run_cap", "abc"),
                 ("revision_rounds_max", 3), ("cap.system", "1"), ("cap.bad.x", "1"), ("analyst_vendor", ""), ("unmetered_ok", True)]:
        with pytest.raises(ConfigError):
            st.set(k, v)


def test_settings_persist_mode_600_and_decimal_access(tmp_path):
    st = S.Settings(tmp_path)
    fill(st)
    assert stat.S_IMODE(os.stat(tmp_path / "settings.json").st_mode) == 0o600
    again = S.Settings(tmp_path)
    assert again.dec("per_run_cap") == Decimal("20") and again.int("quota_per_user") == 3
    assert again.cap("system", "va") == Decimal("10")
    assert again.get("retention_days") is None
    assert again.vendors() == ("va", "vb")


def test_same_vendor_is_a_setting_error_at_run_gate_not_set_time(tmp_path):
    st = S.Settings(tmp_path)
    fill(st)
    st.set("counsel_vendor", "va")
    assert st.vendors() == ("va", "va")


GOOD = {"text_max_chars": 600, "list_max_items": 8, "max_entry_valid_sessions": 3, "max_entry_dist_pct": "2.5", "stop_atr_min": "0.5",
        "stop_atr_max": "3", "min_risk_reward": "1.5", "min_avg_dollar_volume": "5000000",
        "vix_lookback_sessions": 20, "vix_max_stale_days": 2,
        "vix_percentile_cutoff": "80", "vix_atr_multiple_k": "2.0"}


def test_profile_requires_every_threshold_and_names_the_missing(tmp_path):
    for k in GOOD:
        bad = {a: b for a, b in GOOD.items() if a != k}
        with pytest.raises(ConfigError) as e:
            P.parse(bad)
        assert k in e.value.reason


def test_profile_rejects_floats_unknown_keys_bad_ranges():
    for mod in ({"min_risk_reward": 1.5}, {"extra": 1}, {"stop_atr_min": "4"}, {"text_max_chars": 0}, {"max_entry_dist_pct": "-1"}):
        with pytest.raises(ConfigError):
            P.parse({**GOOD, **mod})


def test_profile_hash_is_canonical_and_store_roundtrip(tmp_path):
    p1 = P.parse(GOOD)
    p2 = P.parse(dict(reversed(list(GOOD.items()))))
    assert p1.hash == p2.hash and len(p1.hash) == 64
    assert P.active(tmp_path) is None
    h = P.save(tmp_path, GOOD)
    assert h == p1.hash and P.active(tmp_path) is None            # saved is not active
    P.use(tmp_path, h)
    got = P.active(tmp_path)
    assert got.hash == h and got.min_risk_reward == Decimal("1.5") and got.text_max_chars == 600
    assert P.list_hashes(tmp_path) == [h]
    with pytest.raises(ConfigError):
        P.use(tmp_path, "0" * 64)
    # the hash covers the content: a tampered stored file is refused
    f = tmp_path / "profiles" / f"{h}.json"
    d = json.loads(f.read_text()); d["min_risk_reward"] = "0.1"; f.write_text(json.dumps(d))
    with pytest.raises(ConfigError):
        P.active(tmp_path)
