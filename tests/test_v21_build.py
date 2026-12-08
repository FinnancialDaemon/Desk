"""v2.1 build bullets: price 0 refused, wider credential_env deny-list, tokens --file, feeder_token_file settings, ETF plan refusal."""
import json
import os
import stat

import pytest

from desk import cli, evidence, settings as S, tokens as T
from desk.clock import FakeClock
from desk.errors import ConfigError, Refused
from memstore import MemStore
from rig import NOW
from test_host_settings import FEEDERS, host_settings

FEEDER_NAMES = ("DataFeeder", "NewsFeeder", "Screener", "Registrar-Hub")


# --- 1. prices -----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("v", ["0", "0.0", "0.000000", "-1", 1.5, "x", None])
def test_price_zero_and_bad_values_refused(tmp_path, v):
    st = S.Settings(tmp_path)
    for k in ("price_in_per_mtok.va", "price_out_per_mtok.va"):
        with pytest.raises(ConfigError) as e:
            st.set(k, v)
        if v in ("0", "0.0"):
            assert "notional" in str(e.value.reason)


def test_positive_price_ok_and_zero_on_read_refused(tmp_path):
    st = S.Settings(tmp_path)
    st.set("price_in_per_mtok.va", "0.000001")
    st.data["price_out_per_mtok.va"] = "0"
    with pytest.raises(ConfigError):
        st.price("out", "va")


# --- 2. credential_env ---------------------------------------------------------------------------------------------------------
BAD = ["PATH", "HOME", "SHELL", "IFS", "LD_PRELOAD", "DYLD_X", "PYTHONPATH", "DESK_X", "BASH_ENV", "ENV", "NODE_OPTIONS", "NODE_PATH",
       "PERL5LIB", "RUBYOPT", "GIT_DIR", "SSH_AUTH_SOCK", "HTTP_PROXY", "ALL_PROXY", "no_proxy", "TMPDIR", "USER", "LOGNAME", "PWD",
       "CDPATH", "FINNDAEMON_HOME"]
GOOD = ["VENDOR_KEY", "OPENAI_API_KEY", "ENVIRONMENT_KEY", "USERNAME_KEY", "PROXYKEY", "MY_GIT", "SSHKEY", "PERL"]


@pytest.mark.parametrize("n", BAD)
def test_credential_env_deny_list(tmp_path, n):
    with pytest.raises(ConfigError):
        S.Settings(tmp_path).set("host.analyst.credential_env", n)


@pytest.mark.parametrize("n", GOOD)
def test_credential_env_other_names_allowed(tmp_path, n):
    S.Settings(tmp_path).set("host.analyst.credential_env", n)


# --- 3. tokens --file ----------------------------------------------------------------------------------------------------------
def adm_ok(monkeypatch):
    from desk import admission
    monkeypatch.setattr(admission, "token_admission", lambda *a, **k: None)


def run(tmp_path, *argv, store=None, capsys=None, deps=None):
    d = {"store": store or MemStore(), "clock": FakeClock(NOW), **(deps or {})}
    code = cli.main(["--home", str(tmp_path), *argv], d)
    return code, capsys.readouterr(), d["store"]


def test_create_file_writes_secret_only_to_file(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    f = tmp_path / "t.tok"
    code, out, store = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", "--file", str(f), capsys=capsys)
    assert code == 0
    tok = f.read_text().strip()
    assert tok.startswith("ds_") and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert tok not in out.out and tok not in out.err and str(f) in out.out
    assert tok.split("_", 2)[2] not in out.out
    # never overwritten
    code, out, _ = run(tmp_path, "tokens", "create", "bob.desk", "--ttl", "7d", "--file", str(f), store=store, capsys=capsys)
    assert code == 2 and f.read_text().strip() == tok and not any(r["name"] == "bob.desk" for r in store.tokens.values())


def test_create_file_refuses_symlink_empty_and_ttl_missing(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    target = tmp_path / "real"
    link = tmp_path / "ln"
    link.symlink_to(target)
    assert run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", "--file", str(link), capsys=capsys)[0] == 2
    assert not target.exists()
    assert run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", "--file", "", capsys=capsys)[0] == 2
    assert run(tmp_path, "tokens", "create", "amy.desk", "--file", str(tmp_path / "x"), capsys=capsys)[0] == 2   # --ttl required
    assert not (tmp_path / "x").exists()


def test_create_without_file_still_prints(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    code, out, _ = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", capsys=capsys)
    assert code == 0 and out.out.strip().startswith("ds_")


def test_failed_store_commits_no_file(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    store = MemStore()
    def boom(row): raise RuntimeError("db down")
    store.insert_token = boom
    f = tmp_path / "t.tok"
    with pytest.raises(RuntimeError):
        run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", "--file", str(f), store=store, capsys=capsys)
    assert not f.exists()


def test_rotate_file_secret_only_in_file(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    code, out, store = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", capsys=capsys)
    old = out.out.strip()
    f = tmp_path / "new.tok"
    code, out, _ = run(tmp_path, "tokens", "rotate", "amy.desk", "--grace", "1h", "--file", str(f), store=store, capsys=capsys)
    new = f.read_text().strip()
    assert code == 0 and new != old and new.startswith("ds_") and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert new not in out.out + out.err and str(f) in out.out
    code, _, _ = run(tmp_path, "tokens", "rotate", "amy.desk", "--file", str(f), store=store, capsys=capsys)
    assert code == 2 and f.read_text().strip() == new                     # never overwritten
    # failed store write: no file
    def boom(*a): raise RuntimeError("db down")
    store.set_rotated = boom
    g = tmp_path / "g.tok"
    with pytest.raises(RuntimeError):
        run(tmp_path, "tokens", "rotate", "amy.desk", "--file", str(g), store=store, capsys=capsys)
    assert not g.exists()


def test_rotate_without_file_still_prints(tmp_path, capsys, monkeypatch):
    adm_ok(monkeypatch)
    _, _, store = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", capsys=capsys)
    code, out, _ = run(tmp_path, "tokens", "rotate", "amy.desk", store=store, capsys=capsys)
    assert code == 0 and out.out.strip().startswith("ds_")


# --- 4. feeder_token_file ------------------------------------------------------------------------------------------------------
def tokfile(p, text="tok-abc123\n", mode=0o600):
    p.write_text(text); p.chmod(mode); return str(p)


@pytest.mark.parametrize("n", FEEDER_NAMES)
def test_feeder_token_file_setting_validates(tmp_path, n):
    st = S.Settings(tmp_path)
    for bad in ("relative/p", "", "/", "/a/../b", 5, None, "/a\0b"):
        with pytest.raises(ConfigError):
            st.set(f"feeder_token_file.{n}", bad)
    st.set(f"feeder_token_file.{n}", "/etc/x/y.token")
    with pytest.raises(ConfigError):
        st.set("feeder_token_file.Other", "/a")


def run_cmd(tmp_path, capsys, files=None, skip=None):
    st, _ = host_settings(tmp_path)
    for n in FEEDER_NAMES:
        if n != skip:
            st.set(f"feeder_token_file.{n}", (files or {}).get(n) or tokfile(tmp_path / f"{n}.tok"))
    code = cli.main(["--home", str(tmp_path), "run"], {"store": MemStore(), "clock": FakeClock(NOW), "started_by": "scheduler"})
    return code, capsys.readouterr()


def test_run_names_unset_token_key(tmp_path, capsys):
    code, out = run_cmd(tmp_path, capsys, skip="Screener")
    assert code == 4 and "feeder_token_file.Screener" in out.err and "no_source" not in out.err


@pytest.mark.parametrize("kind", ["missing", "dir", "mode", "empty", "two", "link"])
def test_run_refuses_bad_token_file_naming_key(tmp_path, capsys, kind):
    p = tmp_path / "bad.tok"
    if kind == "missing": pass
    elif kind == "dir": p.mkdir()
    elif kind == "mode": tokfile(p, mode=0o644)
    elif kind == "empty": tokfile(p, "  \n")
    elif kind == "two": tokfile(p, "tok-a\ntok-b\n")
    else:
        (tmp_path / "t").write_text("x"); (tmp_path / "t").chmod(0o600); p.symlink_to(tmp_path / "t")
    code, out = run_cmd(tmp_path, capsys, files={"NewsFeeder": str(p)})
    assert code == 4 and "feeder_token_file.NewsFeeder" in out.err
    assert "tok-" not in out.err


def test_run_with_keys_set_gets_past_no_source(tmp_path, capsys):
    code, out = run_cmd(tmp_path, capsys)
    assert "no_source" not in out.err and "feeder_token_file" not in out.err      # proceeds (then stops elsewhere: no profile)


def test_evidence_from_settings_builds_reader(tmp_path):
    st, _ = host_settings(tmp_path)
    for n in FEEDER_NAMES:
        st.set(f"feeder_token_file.{n}", tokfile(tmp_path / f"{n}.tok"))
    src = evidence.from_settings(st)
    assert isinstance(src, evidence.HttpEvidenceSource)
