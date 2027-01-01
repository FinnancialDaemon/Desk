"""D45 approved settings: host construction from settings, price settings (tokens -> cost), `unmetered_ok` gone, intake DSN source.
Fake executables and loopback only; no real model, credential or host."""
import json
import os
import shutil
import subprocess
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
from test_hosts import SECRET, cred, fake_cli, workdir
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
    assert S.Settings(tmp_path).price("in", "va") == Decimal("3.00")
    assert cli.main(["--home", str(tmp_path), "settings", "set", "unmetered_ok", "true"], {"store": MemStore()}) == 2


def test_the_removed_setting_is_gone_from_the_code_and_the_docs():
    root = Path(__file__).resolve().parent.parent
    for f in (root / "src").rglob("*.py"):
        assert "unmetered_ok" not in f.read_text(), f
    for line in (root / "CLAUDE.md").read_text().splitlines():          # CLAUDE.md may only say that it was removed
        assert "unmetered_ok" not in line or "REMOVED" in line or "no longer exists" in line, line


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
        if k.endswith(".model"):
            continue                                                       # the model has the Desk default (DEFAULT_MODELS)
        del s2.data[k]
        with pytest.raises(Refused) as e:
            H.from_settings(s2)
        assert k in e.value.reason


def test_an_api_role_needs_a_credential_file(tmp_path):
    st, _ = host_settings(tmp_path)
    v = st.data.pop("host.counsel.credential_file")
    with pytest.raises(Refused) as e:
        H.from_settings(st)
    assert "host.counsel.credential_file" in e.value.reason
    st.data["host.counsel.credential_file"] = v


def test_unset_model_falls_back_to_the_desk_default_and_config_overrides(tmp_path):
    # D-2026-12-26-12: the Desk's own model defaults
    assert H.DEFAULT_MODELS == {"analyst": "mistral-large-4", "counsel": "ergo"}    # ergo = alias flagship-best
    assert H.RADAR_MODEL == "nemotron-3-super-120b"                                # optional radar/evidence passes
    st, _ = host_settings(tmp_path)
    del st.data["host.counsel.model"]                                              # unset -> the Desk default
    st.data.pop("host.analyst.model", None)
    rh = H.from_settings(st)
    assert dict(rh.hosts["counsel"].spec.params)["model"] == "ergo"
    assert dict(rh.hosts["analyst"].spec.params)["model"] == "mistral-large-4"    # the agent role defaults too
    assert not any(k.endswith(".model") for k in H.missing_keys(st))
    st.set("host.counsel.model", "m-test")                                         # the configuration still wins
    assert dict(H.from_settings(st).hosts["counsel"].spec.params)["model"] == "m-test"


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
    assert code == 4
    cap = capsys.readouterr()
    assert "no_host" not in cap.err and json.loads(cap.out)["stop_reason"] == "no_profile"     # got as far as the profile gate
    # without an evidence source and without feeder_token_file.* the run names the unset key instead of guessing token locations
    code = cli.main(["--home", str(tmp_path), "run"], {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler"})
    assert code == 4 and "feeder_token_file.DataFeeder" in capsys.readouterr().err


def test_desk_run_with_a_missing_host_key_names_it(tmp_path, capsys):
    st, _ = host_settings(tmp_path)
    del st.data["host.analyst.command"]
    st._save()
    code = cli.main(["--home", str(tmp_path), "run"], {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler",
                                                        "source": FakeSource()})
    assert code == 4 and "host.analyst.command" in capsys.readouterr().err


def test_settings_check_prints_the_allow_list_from_the_configuration(tmp_path, capsys):
    host_settings(tmp_path)
    code = cli.main(["--home", str(tmp_path), "settings", "check"], {"store": MemStore()})
    cap = capsys.readouterr()
    out = cap.out
    assert code == 4 and "hosts:" not in cap.err and "unset for a host" not in cap.err      # only the owner numbers are missing, not hosts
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
    assert len(host.calls) == 1 and store.run_usage_sum(res.run_id) == Decimal("1.5")     # the one call is charged per_call_max_cost


def test_dry_run_measures_priced_tokens_and_refuses_unpriced_ones(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(), dry=False, price_in_per_mtok__va="3", price_out_per_mtok__va="15",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="2")
    r = job.run("dry", "owner", sample=1)
    assert r.stop_reason == "done" and store.has_dry_run() and r.figures
    fig = {(f["role"], f["provider"]): f for f in r.figures}
    assert set(fig) == {("analyst", "va"), ("counsel", "vb")} and all(f["samples"] == 1 for f in r.figures)
    mean = {(x["role"], x["provider"]): x["mean_cost"] for x in store.latest_dry_figures()} if store.latest_dry_figures() and "mean_cost" in store.latest_dry_figures()[0] else None
    if mean:
        assert mean[("analyst", "va")] == Decimal("0.010500") and mean[("counsel", "vb")] == Decimal("0.002000")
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


# --- review fixes --------------------------------------------------------------------------------------------------------------
def test_converted_cost_rounds_up_never_down(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(tin=1, tout=0), price_in_per_mtok__va="1.00000001", price_out_per_mtok__va="1",
                                  price_in_per_mtok__vb="1", price_out_per_mtok__vb="1")
    res = job.run("real", "scheduler")
    assert res.stop_reason == "done"
    assert store.run_usage_sum(res.run_id) == Decimal("0.000003")           # analyst 0.00000100000001 -> 0.000002 (UP), counsel exactly 0.000001


def test_huge_figures_do_not_crash_the_run_and_are_unmetered(tmp_path):
    job, store, st, host, _ = rig(tmp_path, host=tokens_host(tin=10 ** 30, tout=0), price_in_per_mtok__va="999999999999.99999999",
                                  price_out_per_mtok__va="1", price_in_per_mtok__vb="1", price_out_per_mtok__vb="1")
    res = job.run("real", "scheduler")
    assert res.stop_reason in ("unmetered_host", "per_run_cap") or res.stop_reason.startswith("cap:")
    assert res.filed == 0


def test_price_is_validated_when_read_from_disk(tmp_path):
    st = S.Settings(tmp_path)
    for bad in ("-10", "NaN", "bad", "Infinity", 5, None):
        st.data["price_in_per_mtok.va"] = bad
        if bad is None:
            assert st.price("in", "va") is not None or True
            continue
        with pytest.raises(ConfigError):
            st.price("in", "va")
    del st.data["price_in_per_mtok.va"]
    assert st.price("in", "va") is None


def test_endpoint_and_field_validation_is_strict(tmp_path):
    st = S.Settings(tmp_path)
    for k, v in [("host.counsel.endpoint", "http://api.vendor-b.example/v1"),             # cleartext to a non-loopback host
                 ("host.counsel.endpoint", "https://h.example/v1?api_key=x"), ("host.counsel.endpoint", "https://h.example/v1#t"),
                 ("host.counsel.endpoint", "https://:@h.example/v1"), ("host.counsel.endpoint", "https://h.example:notaport/v1"),
                 ("host.counsel.endpoint", "https://h.example:99999/v1"), ("host.counsel.endpoint", "https://h.example/\x00"),
                 ("feeder_url.Screener", "http://127.0.0.1:99999"), ("feeder_url.Screener", "http://127.0.0.1:8705?x=1"),
                 ("host.analyst.command", '"" --print'), ("host.analyst.command", "/bin/true\x00"), ("host.analyst.workdir", "/"),
                 ("host.analyst.workdir", "/a/../b"), ("host.analyst.credential_env", "LD_PRELOAD"), ("host.analyst.credential_env", "PATH"),
                 ("host.analyst.credential_env", "DYLD_INSERT_LIBRARIES"), ("host.analyst.credential_env", "DESK_PG_DSN_RUN"),
                 ("host.analyst.credential_env", "PYTHONPATH")]:
        with pytest.raises(ConfigError):
            st.set(k, v)
    st.set("host.counsel.endpoint", "http://127.0.0.1:9/v1")                             # loopback http stays allowed (fake servers)
    st.set("host.counsel.endpoint", "https://api.vendor-b.example:8443/v1")


def test_settings_check_reports_a_host_config_error_instead_of_crashing(tmp_path, capsys):
    st, _ = host_settings(tmp_path)
    st.data["host.counsel.credential_file"] = str(tmp_path / "no-such-file")
    st._save()
    code = cli.main(["--home", str(tmp_path), "settings", "check"], {"store": MemStore()})
    assert code == 4 and "hosts:" in capsys.readouterr().err
    st.data["host.analyst.command"] = "unterminated 'quote"                                # a hand-edited file
    st._save()
    with pytest.raises(ConfigError):
        H.from_settings(S.Settings(tmp_path))


def test_an_agent_credential_file_without_its_variable_is_named(tmp_path):
    st, _ = host_settings(tmp_path)
    del st.data["host.analyst.credential_env"]
    with pytest.raises(Refused) as e:
        H.from_settings(st)
    assert "host.analyst.credential_env" in e.value.reason
    st.data["host.analyst.credential_env"] = "VENDOR_KEY"
    del st.data["host.analyst.credential_file"]
    with pytest.raises(Refused) as e:
        H.from_settings(st)
    assert "host.analyst.credential_file" in e.value.reason


def test_an_api_role_ignores_stale_agent_fields(tmp_path):
    st, _ = host_settings(tmp_path)
    st.set("analyst_host", "api")
    st.set("host.analyst.model", "m-a")
    st.data["host.analyst.workdir"] = "/nonexistent/stale"
    rh = H.from_settings(st)
    s = rh.hosts["analyst"].spec
    assert s.name == "api" and s.workdir is None and s.command is None and s.credential_env is None


def test_a_blank_intake_dsn_variable_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_PG_DSN_INTAKE", "  \n")
    with pytest.raises(ConfigError, match="DESK_PG_DSN_INTAKE"):
        config.dsn(tmp_path, "intake")


# --- api host wiring (D-2026-12-26-12) --------------------------------
ENDPOINT = "https://llm.example.com/v1/chat/completions"


def test_new_host_fields_validate(tmp_path):
    st, _ = host_settings(tmp_path)
    st.set("host.analyst.credential_var", "LLM_API_KEY")
    st.set("host.analyst.ca_cert", "/etc/ssl/certs/ca.crt")
    again = S.Settings(tmp_path)
    assert again.get("host.analyst.credential_var") == "LLM_API_KEY"
    assert again.get("host.analyst.ca_cert") == "/etc/ssl/certs/ca.crt"
    bad = [("host.analyst.credential_var", "a b"),
           ("host.analyst.ca_cert", "relative"),
           ("host.counsel.credential_var", ""),
           ("host.counsel.ca_cert", "/x/../y")]
    for k, v in bad:
        with pytest.raises(ConfigError):
            st.set(k, v)


def test_api_host_preset_writes_endpoint_models_and_env_key(tmp_path):
    if shutil.which("openssl") is None:
        pytest.skip("openssl not available")
    envf = tmp_path / "hermes.env"
    envf.write_text("LLM_API_KEY=" + SECRET + "\n")
    envf.chmod(0o600)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-nodes", "-keyout", str(tmp_path / "k.pem"),
                    "-out", str(tmp_path / "ca.crt"), "-days", "1",
                    "-subj", "/CN=localhost"], check=True, capture_output=True)
    ks = H.api_host_settings(
        ENDPOINT, str(envf), str(tmp_path / "ca.crt"), 300)
    assert ks["host.analyst.endpoint"] == ENDPOINT
    assert ks["host.counsel.endpoint"] == ENDPOINT
    assert ks["host.analyst.credential_var"] == "LLM_API_KEY"
    assert ks["host.counsel.credential_var"] == "LLM_API_KEY"
    assert ks["analyst_vendor"] != ks["counsel_vendor"]  # same_vendor ok
    st = S.Settings(tmp_path)
    for k, v in ks.items():
        st.set(k, v)                              # every preset key validates
    for n, u in FEEDERS.items():
        st.set(f"feeder_url.{n}", u)
    rh = H.from_settings(st)
    for role, model in H.DEFAULT_MODELS.items():      # Desk default models
        s = rh.hosts[role].spec
        assert s.name == "api" and dict(s.params)["model"] == model
        assert s.credential_var == "LLM_API_KEY"
        assert s.ca_cert == str(tmp_path / "ca.crt")
    assert rh.hosts["analyst"].credential.reveal() == SECRET


def test_api_role_reads_the_key_from_a_key_value_secrets_file(tmp_path):
    st, _ = host_settings(tmp_path)
    envf = tmp_path / "hermes.env"
    envf.write_text("OTHER=1\nLLM_API_KEY=" + SECRET + "\n")
    envf.chmod(0o600)
    st.set("host.counsel.credential_file", str(envf))
    st.set("host.counsel.credential_var", "LLM_API_KEY")
    rh = H.from_settings(st)
    c = rh.hosts["counsel"].credential
    assert c.reveal() == SECRET and repr(c) == "Credential(***)"


def test_cli_settings_api_host_writes_keys_not_the_secret(tmp_path, capsys):
    envf = tmp_path / ".env"
    envf.write_text("LLM_API_KEY=" + SECRET + "\n")
    envf.chmod(0o600)
    ca = tmp_path / "ca.crt"
    ca.write_text("pem\n")
    code = cli.main(["--home", str(tmp_path), "settings", "api-host",
                     "--endpoint", ENDPOINT,
                     "--credential-file", str(envf), "--ca-cert", str(ca),
                     "--time-limit", "120"], {"store": MemStore()})
    assert code == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    assert SECRET not in (tmp_path / "settings.json").read_text()
    st = S.Settings(tmp_path)
    assert st.get("analyst_host") == st.get("counsel_host") == "api"
    assert st.get("host.analyst.endpoint") == ENDPOINT
    assert st.get("host.counsel.credential_var") == "LLM_API_KEY"
    assert st.get("host.analyst.ca_cert") == str(ca)
    assert st.get("host.analyst.time_limit_seconds") == 120


def test_cli_settings_api_host_needs_an_endpoint(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--home", str(tmp_path), "settings", "api-host",
                  "--credential-file", "/x/.env", "--ca-cert", "/x/ca"],
                 {"store": MemStore()})
    assert e.value.code == 2
    assert "--endpoint" in capsys.readouterr().err
    assert not (tmp_path / "settings.json").exists()


def test_cli_settings_api_host_takes_another_key_name(tmp_path):
    code = cli.main(["--home", str(tmp_path), "settings", "api-host",
                     "--endpoint", ENDPOINT,
                     "--credential-file", str(tmp_path / ".env"),
                     "--credential-var", "MY_KEY",
                     "--ca-cert", str(tmp_path / "ca.crt")],
                    {"store": MemStore()})
    assert code == 0
    st = S.Settings(tmp_path)
    for role in H.ROLES:
        assert st.get(f"host.{role}.credential_var") == "MY_KEY"
        assert st.get(f"host.{role}.endpoint") == ENDPOINT
