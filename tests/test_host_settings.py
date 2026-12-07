"""D45 approved settings: host construction from settings, price settings (tokens -> cost), `unmetered_ok` gone, intake DSN source.
Fake executables and loopback only; no real model, credential or host."""
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from desk import cli, config, gates
from desk import hosts as H
from desk import settings as S
from desk.clock import FakeClock
from desk.errors import ConfigError, Refused
from desk.host import HostResult, Usage
from fakes import FakeHost
from fixtures import FakeSource, draft
from memstore import MemStore
from rig import NOW, bundles, counsel, rig
from test_hosts import cred, fake_cli, workdir
from test_settings_profile import FULL, fill

FEEDERS = {"DataFeeder": "http://127.0.0.1:8703", "NewsFeeder": "http://127.0.0.1:8701", "Screener": "http://127.0.0.1:8705",
           "Registrar-Hub": "http://127.0.0.1:8707"}


def host_settings(tmp_path, st=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    exe, log = fake_cli(tmp_path)
    st = st or S.Settings(tmp_path)
    fill(st)
    st.set("analyst_host", "claude")
    st.set("counsel_host", "api")
    st.set("host.analyst.endpoint", "https://api.vendor-a.example/v1")
    st.set("host.analyst.command", f"{exe} --print")
    st.set("host.analyst.workdir", str(workdir(tmp_path)))
    st.set("host.analyst.time_limit_seconds", 30)
    st.set("host.analyst.credential_file", str(cred(tmp_path)))
    st.set("host.analyst.credential_env", "VENDOR_KEY")
    st.set("host.counsel.endpoint", "https://api.vendor-b.example/v1/chat/completions")
    st.set("host.counsel.credential_file", str(cred(tmp_path, name="cred2")))
    st.set("host.counsel.time_limit_seconds", 30)
    st.set("host.counsel.model", "m-test")
    for n, u in FEEDERS.items():
        st.set(f"feeder_url.{n}", u)
    return st, log


# --- settings ------------------------------------------------------------------------------------------------------------------
def test_new_setting_names_validate_and_persist(tmp_path):
    st, _ = host_settings(tmp_path)
    again = S.Settings(tmp_path)
    assert again.get("analyst_host") == "claude" and again.get("host.analyst.time_limit_seconds") == 30
    for k, v in [("analyst_host", "gpt"), ("host.analyst.time_limit_seconds", 0), ("host.analyst.time_limit_seconds", "5"),
                 ("host.other.endpoint", "https://x"), ("host.analyst.endpoint", "ftp://x"), ("host.analyst.endpoint", "https://u:p@x"),
                 ("host.analyst.command", ""), ("host.analyst.workdir", "relative"), ("host.analyst.credential_env", "a b"),
                 ("host.analyst.model", "x y"), ("feeder_url.Other", "http://127.0.0.1:1"), ("feeder_url.Screener", "nope"),
                 ("price_in_per_mtok.Bad Vendor", "1"), ("price_in_per_mtok.va", "-1"), ("price_out_per_mtok.va", 1.5),
                 ("unmetered_ok", True), ("unmetered_ok", "true")]:
        with pytest.raises(ConfigError):
            st.set(k, v)


def test_cli_settings_set_parses_the_time_limit_as_an_integer(tmp_path, capsys):
    assert cli.main(["--home", str(tmp_path), "settings", "set", "host.counsel.time_limit_seconds", "45"], {"store": MemStore()}) == 0
    assert S.Settings(tmp_path).get("host.counsel.time_limit_seconds") == 45
    assert cli.main(["--home", str(tmp_path), "settings", "set", "price_in_per_mtok.va", "3.00"], {"store": MemStore()}) == 0
    assert cli.main(["--home", str(tmp_path), "settings", "set", "unmetered_ok", "true"], {"store": MemStore()}) == 2


def test_the_removed_setting_is_gone_from_the_code_and_the_docs():
    root = Path(__file__).resolve().parent.parent
    for f in list((root / "src").rglob("*.py")) + [root / "CLAUDE.md"]:
        assert "unmetered_ok" not in f.read_text() or f.name == "CLAUDE.md", f   # CLAUDE.md may say it was removed
    assert "unmetered_ok" not in (root / "src" / "desk" / "gates.py").read_text()


# --- host construction ---------------------------------------------------------------------------------------------------------
def test_from_settings_builds_both_hosts_with_vendors_and_params(tmp_path):
    st, _ = host_settings(tmp_path)
    rh = H.from_settings(st)
    assert rh.vendors() == ("va", "vb")
    a, c = rh.hosts["analyst"], rh.hosts["counsel"]
    assert a.spec.name == "claude" and a.spec.command[1:] == ("--print",) and a.spec.credential_env == "VENDOR_KEY"
    assert c.spec.name == "api" and dict(c.spec.params) == {"model": "m-test"} and c.spec.time_limit_seconds == 30
    assert H.feeders_from_settings(st) == FEEDERS
    assert "127.0.0.1:8703" in rh.allow_list(H.feeders_from_settings(st))


def test_every_missing_key_is_named_and_nothing_is_defaulted(tmp_path):
    st = S.Settings(tmp_path)
    with pytest.raises(Refused) as e:
        H.from_settings(st)
    assert e.value.stop_reason == "missing_setting:analyst_host"
    for k in ("analyst_host", "counsel_host", "analyst_vendor", "counsel_vendor", "feeder_url.DataFeeder", "feeder_url.Registrar-Hub"):
        assert k in e.value.reason
    st, _ = host_settings(tmp_path / "full")
    for k in [k for k in st.data if k.startswith(("host.", "feeder_url."))] + ["analyst_host"]:
        s2, _ = host_settings(tmp_path / ("m" + k.replace(".", "_")))
        if k in ("host.analyst.credential_file", "host.analyst.credential_env"):
            continue                                                       # optional for an agent host
        del s2.data[k]
        with pytest.raises(Refused) as e:
            H.from_settings(s2)
        assert k in e.value.reason


def test_an_api_role_needs_a_model_and_a_credential_file(tmp_path):
    st, _ = host_settings(tmp_path)
    for k in ("host.counsel.model", "host.counsel.credential_file"):
        v = st.data.pop(k)
        with pytest.raises(Refused) as e:
            H.from_settings(st)
        assert k in e.value.reason
        st.data[k] = v


def test_equal_vendors_are_still_refused(tmp_path):
    st, _ = host_settings(tmp_path)
    st.set("counsel_vendor", "va")
    with pytest.raises(Refused) as e:
        H.from_settings(st)
    assert e.value.stop_reason == "same_vendor"


def test_desk_run_builds_hosts_from_settings_and_no_longer_stops_no_host(tmp_path, capsys):
    host_settings(tmp_path)
    deps = {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler", "source": FakeSource()}
    code = cli.main(["--home", str(tmp_path), "run"], deps)
    cap = capsys.readouterr()
    assert "no_host" not in cap.err and json.loads(cap.out)["stop_reason"] == "no_profile"     # got as far as the profile gate
    # without an evidence source the run says what is missing instead of guessing token locations
    code = cli.main(["--home", str(tmp_path), "run"], {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler"})
    assert code == 4 and "no_source" in capsys.readouterr().err


def test_desk_run_with_a_missing_host_key_names_it(tmp_path, capsys):
    st, _ = host_settings(tmp_path)
    del st.data["host.analyst.command"]
    st._save()
    code = cli.main(["--home", str(tmp_path), "run"], {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler",
                                                        "source": FakeSource()})
    assert code == 4 and "host.analyst.command" in capsys.readouterr().err


def test_settings_check_prints_the_allow_list_from_the_configuration(tmp_path, capsys):
    host_settings(tmp_path)
    cli.main(["--home", str(tmp_path), "settings", "check"], {"store": MemStore()})
    out = capsys.readouterr().out
    assert "api.vendor-b.example:443" in out and "127.0.0.1:8703" in out


# --- prices --------------------------------------------------------------------------------------------------------------------
def tokens_host(cost=None, tin=1000, tout=500):
    return FakeHost({"analyst": [json.dumps(draft())], "counsel": [counsel("approve")]}, usage=Usage(tin, tout, cost))


def test_tokens_without_cost_are_converted_with_the_owners_prices(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(), price_in_per_mtok__va="3", price_out_per_mtok__va="15",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="2")
    res = job.run("real", "scheduler")
    assert res.stop_reason == "done" and res.filed == 1
    # analyst 1000*3/1e6 + 500*15/1e6 = 0.0105 ; counsel 1000*1/1e6 + 500*2/1e6 = 0.002
    assert store.run_usage_sum(res.run_id) == Decimal("0.0125")


def test_a_reported_cost_wins_over_the_price(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(cost=Decimal("0.5")), price_in_per_mtok__va="3", price_out_per_mtok__va="15",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="2")
    res = job.run("real", "scheduler")
    assert res.stop_reason == "done" and store.run_usage_sum(res.run_id) == Decimal("1.0")


def test_unset_price_means_unmetered_and_a_real_run_is_refused(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(), price_in_per_mtok__va="3")          # output price missing
    res = job.run("real", "scheduler")
    assert res.stop_reason == "unmetered_host" and res.filed == 0 and not bundles(tmp_path)
    assert store.processed_refs(job.profile.hash) == set()


def test_dry_run_measures_priced_tokens_and_refuses_unpriced_ones(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(), dry=False, price_in_per_mtok__va="3", price_out_per_mtok__va="15",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="2")
    r = job.run("dry", "owner", sample=1)
    assert r.stop_reason == "done" and store.has_dry_run() and r.figures
    job2, store2, *_ = rig(tmp_path / "np", host=tokens_host(), dry=False)
    r2 = job2.run("dry", "owner", sample=1)
    assert r2.stop_reason == "unmetered_host" and not store2.has_dry_run() and r2.figures == []


def test_a_cap_still_applies_to_the_converted_cost(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(tin=1_000_000, tout=0), price_in_per_mtok__va="200", price_out_per_mtok__va="1",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="1", per_run_cap="150", per_call_max_cost="1")
    res = job.run("real", "scheduler")
    assert res.stop_reason == "per_run_cap" and res.filed == 0


# --- an unmetered host is refused at the gate, no override ---------------------------------------------------------------------
def test_real_gate_refuses_a_host_that_cannot_report_usage(tmp_path):
    job, store, st, host, src = rig(tmp_path, host=FakeHost({"analyst": ["{}"], "counsel": ["{}"]}, reports_usage=False))
    assert job.run("real", "scheduler").stop_reason == "unmetered_host" and not host.calls


# --- intake DSN ---------------------------------------------------------------------------------------------------------------
def test_intake_dsn_comes_only_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("DESK_PG_DSN_INTAKE", raising=False)
    (tmp_path / "secrets").mkdir()
    f = tmp_path / "secrets" / "pg_intake.dsn"
    f.write_text("postgresql://i:p@h/db\n"); f.chmod(0o600)
    with pytest.raises(ConfigError, match="DESK_PG_DSN_INTAKE"):
        config.dsn(tmp_path, "intake")                                      # a file in the home or the run job's folder is never read
    monkeypatch.setenv("DESK_PG_DSN_INTAKE", " postgresql://i:p@h/other \n")
    assert config.dsn(tmp_path, "intake") == "postgresql://i:p@h/other"


def test_the_run_job_keeps_its_own_file_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("DESK_PG_DSN_RUN", raising=False)
    (tmp_path / "secrets").mkdir()
    f = tmp_path / "secrets" / "pg_run.dsn"
    f.write_text("postgresql://r:p@h/db\n"); f.chmod(0o600)
    assert config.dsn(tmp_path, "run") == "postgresql://r:p@h/db"
    monkeypatch.setenv("DESK_PG_DSN_INTAKE", "postgresql://i:p@h/db")
    assert config.dsn(tmp_path, "run") == "postgresql://r:p@h/db"


def test_the_daemon_never_reads_a_dsn_file_under_the_run_jobs_secrets(tmp_path, monkeypatch):
    monkeypatch.delenv("DESK_PG_DSN_INTAKE", raising=False)
    monkeypatch.setenv("DESK_HOME", str(tmp_path))
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "pg_intake.dsn").write_text("postgresql://i:p@h/db\n")
    (tmp_path / "secrets" / "pg_intake.dsn").chmod(0o600)
    with pytest.raises(ConfigError):
        cli._store(type("A", (), {"home": None})(), "intake", None)
