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


# --- review fixes --------------------------------------------------------------------------------------------------------------
from desk import creds


def test_rotate_audit_failure_rolls_back_secret_and_discards_file(tmp_path):
    store = MemStore()
    svc = T.TokenService(store, FakeClock(NOW))
    _, old = svc.create("amy.desk", "7d")
    before = dict(next(iter(store.tokens.values())))
    def boom(*a): raise RuntimeError("audit down")
    store.add_audit = boom
    sf = creds.SecretFile(tmp_path / "n.tok")
    with pytest.raises(RuntimeError):
        svc.rotate("amy.desk", deliver=sf)
    assert next(iter(store.tokens.values())) == before and not (tmp_path / "n.tok").exists()
    assert svc.verify(old)                                           # the old secret still works


def test_create_audit_failure_leaves_no_token_and_no_file(tmp_path):
    store = MemStore()
    def boom(*a): raise RuntimeError("audit down")
    store.add_audit = boom
    svc = T.TokenService(store, FakeClock(NOW))
    with pytest.raises(RuntimeError):
        svc.create("amy.desk", "7d", deliver=creds.SecretFile(tmp_path / "n.tok"))
    assert not store.tokens and not (tmp_path / "n.tok").exists()


def test_file_kept_when_rollback_cannot_be_confirmed(tmp_path):
    store = MemStore()
    svc = T.TokenService(store, FakeClock(NOW))
    svc.create("amy.desk", "7d")
    def boom(*a): raise RuntimeError("down")
    store.rotate_token_audited = boom
    store.get_token = boom
    with pytest.raises(RuntimeError):
        svc.rotate("amy.desk", deliver=creds.SecretFile(tmp_path / "n.tok"))
    assert (tmp_path / "n.tok").exists()


def test_deliver_write_failure_always_discards(tmp_path):
    class Bad:
        path = str(tmp_path / "f")
        def write(self, s):
            open(self.path, "w").write("partial"); raise OSError("disk")
        def discard(self):
            os.unlink(self.path)
    svc = T.TokenService(MemStore(), FakeClock(NOW))
    with pytest.raises(OSError):
        svc.create("amy.desk", "7d", deliver=Bad())
    assert not (tmp_path / "f").exists()


def test_secretfile_refuses_symlinked_parent(tmp_path):
    real = tmp_path / "real"; real.mkdir()
    (tmp_path / "ln").symlink_to(real)
    with pytest.raises(ConfigError):
        creds.SecretFile(tmp_path / "ln" / "x.tok")
    sf = creds.SecretFile(real / "x.tok"); sf.write("s")
    assert stat.S_IMODE((real / "x.tok").stat().st_mode) == 0o600


def test_from_settings_revalidates_path_on_read(tmp_path):
    st, _ = host_settings(tmp_path)
    for n in FEEDER_NAMES:
        st.set(f"feeder_token_file.{n}", tokfile(tmp_path / f"{n}.tok"))
    st.data["feeder_token_file.Screener"] = "relative.tok"
    with pytest.raises(Refused) as e:
        evidence.from_settings(st)
    assert "feeder_token_file.Screener" in e.value.reason
    st.data["feeder_token_file.Screener"] = str(tmp_path) + "/../x"
    with pytest.raises(Refused):
        evidence.from_settings(st)


@pytest.mark.parametrize("kind", ["mode", "empty", "two", "link", "dir", "missing"])
def test_token_file_errors_never_quote_contents(tmp_path, kind):
    p = tmp_path / "s.tok"
    secret = "SUPERSECRETVALUE123"
    if kind == "mode": tokfile(p, secret, 0o644)
    elif kind == "empty": tokfile(p, "\n")
    elif kind == "two": tokfile(p, secret + "\n" + secret + "\n")
    elif kind == "dir": p.mkdir()
    elif kind == "link":
        tokfile(tmp_path / "t", secret); p.symlink_to(tmp_path / "t")
    st, _ = host_settings(tmp_path)
    for n in FEEDER_NAMES:
        st.set(f"feeder_token_file.{n}", str(p))
    with pytest.raises((Refused, ConfigError)) as e:
        evidence.from_settings(st)
    assert secret not in e.value.reason and secret not in str(e.value)
    with pytest.raises(ConfigError) as e2:
        creds.load_credential(p)
    assert secret not in e2.value.reason


def test_audit_user_reaches_every_name_create_allows(tmp_path, capsys):
    store = MemStore()
    svc = T.TokenService(store, FakeClock(NOW))
    for user in ("a", "9lives", "a" * 24, "a" * 29):
        svc.create(f"{user}.desk", "7d")
        code, out, _ = run(tmp_path, "tokens", "audit", "--user", user, "--json", store=store, capsys=capsys)
        assert code == 0 and [r["name"] for r in json.loads(out.out)] == [f"{user}.desk"]
    assert run(tmp_path, "tokens", "audit", "--user", "a" * 30, "--json", store=store, capsys=capsys)[0] == 2


@pytest.mark.parametrize("url,ok", [("http://feeder.example:8703", False), ("http://10.0.0.5:8703", False), ("https://feeder.example", True),
                                    ("http://127.0.0.1:8703", True), ("http://localhost:8703", True), ("http://[::1]:8703", True)])
def test_token_never_travels_in_clear(tmp_path, url, ok):
    st, _ = host_settings(tmp_path)
    for n in FEEDER_NAMES:
        st.set(f"feeder_token_file.{n}", tokfile(tmp_path / f"{n}.tok"))
    st.data["feeder_url.NewsFeeder"] = url
    if ok:
        evidence.from_settings(st)
    else:
        with pytest.raises(ConfigError) as e:
            evidence.from_settings(st)
        assert "feeder_url.NewsFeeder" in e.value.reason


@pytest.mark.parametrize("verb", ["create", "rotate"])
def test_file_path_with_dotdot_refused(tmp_path, capsys, monkeypatch, verb):
    adm_ok(monkeypatch)
    (tmp_path / "d").mkdir()
    p = str(tmp_path / "d" / ".." / "x.tok")
    store = MemStore()
    T.TokenService(store, FakeClock(NOW)).create("amy.desk", "7d")
    argv = ["tokens", "create", "bob.desk", "--ttl", "7d"] if verb == "create" else ["tokens", "rotate", "amy.desk"]
    code, out, _ = run(tmp_path, *argv, "--file", p, store=store, capsys=capsys)
    assert code == 2 and not (tmp_path / "x.tok").exists()


def test_empty_database_is_a_one_line_refusal(tmp_path, capsys, monkeypatch):
    import psycopg
    adm_ok(monkeypatch)
    store = MemStore()
    def boom(*a, **k): raise psycopg.errors.UndefinedTable('relation "token" does not exist')
    store.name_taken = boom
    code, out, _ = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", store=store, capsys=capsys)
    assert code == 4 and "schema is not installed" in out.err and "Traceback" not in out.err and len(out.err.strip().splitlines()) == 1
