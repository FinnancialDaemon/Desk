"""desk.md section 11 items 2 (gate), 3 (budget), 4 (admission)."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from desk import admission, gates
from desk import settings as S
from desk import tokens as T
from desk.clock import FakeClock
from desk.errors import ConfigError, Refused
from desk.host import Usage
from desk.meter import CapStop, Meter
from fakes import FakeHost
from fixtures import profile
from memstore import MemStore
from test_settings_profile import FULL, fill

NOW = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


def full_settings(tmp_path, **over):
    st = S.Settings(tmp_path)
    fill(st)
    for k, v in over.items():
        st.set(k.replace("__", "."), v)
    return st


def with_dry(store):
    rid = str(uuid.uuid4())
    store.insert_run(rid, "dry", NOW, "p")
    store.finish_run(rid, NOW, True, "done", 1, 0, 0)
    return rid


# --- gate ---------------------------------------------------------------------------------------------------------------------
def test_gate_passes_when_everything_is_in_place(tmp_path):
    store = MemStore(); with_dry(store)
    gates.check_real(full_settings(tmp_path), profile(), store, FakeHost({}))


def test_gate_refusals_each_with_a_stop_reason(tmp_path):
    store = MemStore()
    st = full_settings(tmp_path)
    host = FakeHost({})
    with pytest.raises(Refused) as e:
        gates.check_real(st, None, store, host)
    assert e.value.stop_reason == "no_profile"
    with pytest.raises(Refused) as e:
        gates.check_real(S.Settings(tmp_path / "empty"), profile(), store, host)
    assert e.value.stop_reason.startswith("missing_setting:")
    with pytest.raises(Refused) as e:
        gates.check_real(st, profile(), store, host)
    assert e.value.stop_reason == "no_dry_run"
    with_dry(store)
    st.set("counsel_vendor", "va")
    with pytest.raises(Refused) as e:
        gates.check_real(st, profile(), store, host)
    assert e.value.stop_reason == "same_vendor"
    st.set("counsel_vendor", "vb")
    with pytest.raises(Refused) as e:
        gates.check_real(st, profile(), store, FakeHost({}, reports_usage=False))
    assert e.value.stop_reason == "unmetered_host"
    with pytest.raises(ConfigError):                                  # no override exists any more
        st.set("unmetered_ok", True)
    with pytest.raises(Refused):
        gates.check_real(st, profile(), store, FakeHost({}, reports_usage=False))


def test_each_unset_budget_setting_is_refused_by_name(tmp_path):
    store = MemStore(); with_dry(store)
    for k in FULL:
        st = S.Settings(tmp_path / k.replace(".", "_"))
        fill(st, skip=(k,))
        with pytest.raises(Refused) as e:
            gates.check_real(st, profile(), store, FakeHost({}))
        assert e.value.stop_reason == f"missing_setting:{k}"


def test_dry_gate_needs_profile_vendors_metering_not_caps(tmp_path):
    st = S.Settings(tmp_path)
    st.set("analyst_vendor", "va"); st.set("counsel_vendor", "vb")
    gates.check_dry(st, profile(), FakeHost({}))
    with pytest.raises(Refused):
        gates.check_dry(st, None, FakeHost({}))
    with pytest.raises(Refused):
        gates.check_dry(st, profile(), FakeHost({}, reports_usage=False))
    st.set("counsel_vendor", "va")
    with pytest.raises(Refused):
        gates.check_dry(st, profile(), FakeHost({}))


# --- budget -------------------------------------------------------------------------------------------------------------------
def meter(tmp_path, store=None, run_id=None, **over):
    store = store or MemStore()
    rid = run_id or str(uuid.uuid4())
    store.insert_run(rid, "real", NOW, "p")
    return Meter(store, full_settings(tmp_path, **over), FakeClock(NOW), rid), store, rid


def test_cap_stops_between_calls_and_names_pool_and_provider(tmp_path):
    m, store, rid = meter(tmp_path, cap__system__va="3", per_call_max_cost="1.5")
    m.check("system", "va")
    m.record("analyst", "system", "va", "c1", Usage(1, 1, Decimal("1.5")))
    m.check("system", "va")                                   # 1.5 + 1.5 <= 3
    m.record("analyst", "system", "va", "c1", Usage(1, 1, Decimal("1.5")))
    with pytest.raises(CapStop) as e:
        m.check("system", "va")                               # 3 + 1.5 > 3
    assert e.value.stop_reason == "cap:system:va"


def test_pools_never_borrow(tmp_path):
    m, store, rid = meter(tmp_path, cap__system__va="3", cap__submission__va="3", per_call_max_cost="1")
    for _ in range(3):
        m.check("system", "va")
        m.record("analyst", "system", "va", "c", Usage(1, 1, Decimal("1")))
    with pytest.raises(CapStop) as e:
        m.check("system", "va")
    assert e.value.stop_reason == "cap:system:va"
    m.check("submission", "va")
    m.record("analyst", "submission", "va", "s", Usage(1, 1, Decimal("1")))
    assert store.usage_sum("submission", "va", NOW - timedelta(days=1)) == 1 and store.usage_sum("system", "va", NOW - timedelta(days=1)) == 3


def test_unused_cap_does_not_carry_over_and_yesterday_does_not_count(tmp_path):
    m, store, rid = meter(tmp_path, cap__system__va="2", per_call_max_cost="1")
    store.add_usage(rid, "analyst", "system", "va", "c", 1, 1, Decimal("2"), NOW - timedelta(days=1))     # yesterday: spent the whole cap
    m.check("system", "va")                                                                                 # today starts fresh
    m.record("analyst", "system", "va", "c", Usage(1, 1, Decimal("1")))
    m.check("system", "va")
    m.record("analyst", "system", "va", "c", Usage(1, 1, Decimal("1")))
    with pytest.raises(CapStop):
        m.check("system", "va")                                # no 2 + 2 = 4 of accumulated allowance: today's cap is still 2


def test_per_run_cap(tmp_path):
    m, store, rid = meter(tmp_path, per_run_cap="2", per_call_max_cost="1", cap__system__va="100", cap__system__vb="100")
    m.record("analyst", "system", "va", "c", Usage(1, 1, Decimal("1")))
    m.check("system", "vb")
    m.record("counsel", "system", "vb", "c", Usage(1, 1, Decimal("1")))
    with pytest.raises(CapStop) as e:
        m.check("system", "va")
    assert e.value.stop_reason == "per_run_cap"


def test_unreadable_usage_counts_as_the_per_call_maximum_never_zero(tmp_path):
    m, store, rid = meter(tmp_path, per_call_max_cost="1.25")
    assert m.record("analyst", "system", "va", "c", None) == Decimal("1.25")
    assert m.record("analyst", "system", "va", "c", Usage(5, 5, None)) == Decimal("1.25")
    assert store.run_usage_sum(rid) == Decimal("2.50")


def test_missing_cap_refuses_by_name(tmp_path):
    m, *_ = meter(tmp_path)
    m.settings.data.pop("cap.system.va")
    with pytest.raises(Refused) as e:
        m.check("system", "va")
    assert e.value.stop_reason == "missing_setting:cap.system.va"


# --- admission ----------------------------------------------------------------------------------------------------------------
def dry_with_costs(store, a="2", b="1", pool="submission"):
    rid = with_dry(store)
    store.add_dry_figure(rid, pool, "va", "analyst", 5, Decimal(a), Decimal(a))
    store.add_dry_figure(rid, pool, "vb", "counsel", 5, Decimal(b), Decimal(b))


def test_admission_refused_without_dry_run(tmp_path):
    with pytest.raises(Refused) as e:
        admission.check(full_settings(tmp_path), MemStore(), 1)
    assert e.value.stop_reason == "no_dry_run"


def test_admission_product_against_the_pool_cap(tmp_path):
    store = MemStore(); dry_with_costs(store, "2", "1")           # quota 3, caps 5: 3*1*2=6 > 5 for va
    problems = admission.check(full_settings(tmp_path), store, 1)
    assert len(problems) == 1 and problems[0].startswith("va:")
    assert admission.check(full_settings(tmp_path / "b", cap__submission__va="6"), store, 1) == []
    assert admission.check(full_settings(tmp_path / "c", cap__submission__va="6"), store, 2)      # two tokens: 12 > 6


def test_enable_submissions_refused_when_product_exceeds_pool(tmp_path):
    store = MemStore(); dry_with_costs(store, "2", "1")
    st = full_settings(tmp_path)
    store.insert_token({"id": "a" * 16, "name": "amy.desk", "scopes": ["submit"], "secret_sha256": "x", "created_at": NOW,
                        "expires_at": NOW + timedelta(days=1), "revoked_at": None})
    with pytest.raises(Refused) as e:
        admission.enable_submissions(st, store)
    assert e.value.stop_reason == "admission" and st.get("submissions_enabled") is None
    st.set("cap.submission.va", "6")
    admission.enable_submissions(st, store)
    assert st.get("submissions_enabled") is True


def test_new_submit_token_refused_when_it_breaks_the_product(tmp_path):
    store = MemStore(); dry_with_costs(store, "1", "1")           # quota 3, cap 5: 3*1*1 = 3 ok for one token; two tokens 6 > 5
    st = full_settings(tmp_path)
    svc = T.TokenService(store, FakeClock(NOW))
    adm = admission.token_admission(st, store)
    svc.create("amy.desk", "7d", admission=adm)
    with pytest.raises(Refused):
        svc.create("bob.desk", "7d", admission=adm)
    assert not store.name_taken("bob.desk")
