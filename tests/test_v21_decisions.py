"""2026-12-08 decide session items 4 and 9: schema install, restart notice, atomic secret file, one user-name validator, wider env deny-list."""
import json
import os

import pytest

from desk import cli, ddl, settings as S, tokens as T
from desk.clock import FakeClock
from desk.creds import SecretFile
from desk.errors import ConfigError
from memstore import MemStore
from rig import NOW


def run(tmp_path, *argv, deps=None, capsys=None):
    d = {"store": MemStore(), "clock": FakeClock(NOW), **(deps or {})}
    code = cli.main(["--home", str(tmp_path), *argv], d)
    return code, capsys.readouterr(), d


# (a) desk schema install
class FakeConn:
    def __init__(self, exists):
        self.exists, self.sql = exists, []

    def execute(self, s, *a):
        self.sql.append(s)
        class R:
            def fetchone(_):
                return ("submission" if self.exists else None,)
        return R()

    def commit(self): pass
    def close(self): pass


def test_schema_install_created_then_unchanged(tmp_path, capsys):
    c = FakeConn(False)
    code, out, _ = run(tmp_path, "schema", "install", deps={"schema_conn": c}, capsys=capsys)
    assert code == 0 and out.out.strip() == "created" and any("CREATE TABLE submission" in s for s in c.sql)
    c2 = FakeConn(True)
    code, out, _ = run(tmp_path, "schema", "install", deps={"schema_conn": c2}, capsys=capsys)
    assert code == 0 and out.out.strip() == "unchanged" and not any("CREATE" in s for s in c2.sql)


def test_schema_install_refuses_without_dsn(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DESK_PG_DSN_OWNER", raising=False)
    code, out, _ = cli.main(["--home", str(tmp_path), "schema", "install"], {}), capsys.readouterr(), None
    assert code == 4 and len(out.err.strip().splitlines()) == 1 and "DESK_PG_DSN_OWNER" in out.err


def test_schema_install_missing_roles_is_a_one_line_refusal_and_keeps_injected_conn(tmp_path, capsys):
    import psycopg
    class C(FakeConn):
        closed = False
        def execute(self, s, *a):
            if s.startswith("GRANT"):
                raise psycopg.errors.UndefinedObject('role "desk_intake" does not exist')
            return super().execute(s, *a)
        def close(self): self.closed = True
    c = C(False)
    code, out, _ = run(tmp_path, "schema", "install", deps={"schema_conn": c}, capsys=capsys)
    assert code == 4 and len(out.err.strip().splitlines()) == 1 and "desk_intake" in out.err and "desk_run" in out.err
    assert not c.closed


# (d) restart notice
def test_settings_set_prints_restart_line(tmp_path, capsys):
    code, out, _ = run(tmp_path, "settings", "set", "quota_per_user", "3", capsys=capsys)
    assert code == 0 and out.out.strip().splitlines()[-1] == "restart intake to apply"


# (f) no partial secret file
def test_failed_write_leaves_no_file_and_no_temp(tmp_path, monkeypatch):
    def boom(fd): raise OSError("disk")
    monkeypatch.setattr(os, "fsync", boom)
    sf = SecretFile(tmp_path / "s.tok")
    with pytest.raises(ConfigError):
        sf.write("secret")
    assert os.listdir(tmp_path) == []


def test_unlink_failure_after_link_removes_the_second_copy(tmp_path, monkeypatch):
    real = os.unlink
    def flaky(p, *a, **k):
        if str(p).endswith(".tmp"):
            raise OSError("busy")
        return real(p, *a, **k)
    monkeypatch.setattr(os, "unlink", flaky)
    with pytest.raises(ConfigError, match="could not be removed"):
        SecretFile(tmp_path / "s.tok").write("secret")
    assert not (tmp_path / "s.tok").exists()


def test_write_ok_mode_600_and_no_temp_left(tmp_path):
    sf = SecretFile(tmp_path / "s.tok"); sf.write("abc")
    assert os.listdir(tmp_path) == ["s.tok"] and (tmp_path / "s.tok").read_text() == "abc\n"
    assert os.stat(tmp_path / "s.tok").st_mode & 0o777 == 0o600


def test_write_never_overwrites_a_file_created_meanwhile(tmp_path):
    sf = SecretFile(tmp_path / "s.tok")
    (tmp_path / "s.tok").write_text("other")
    with pytest.raises(ConfigError):
        sf.write("abc")
    assert (tmp_path / "s.tok").read_text() == "other" and os.listdir(tmp_path) == ["s.tok"]


# (g) one user validator
def test_user_name_24_ok_25_refused_in_create_and_audit(tmp_path, capsys, monkeypatch):
    from desk import admission
    monkeypatch.setattr(admission, "token_admission", lambda *a, **k: None)
    u24, u25 = "a" * 24, "a" * 25
    store = MemStore()
    assert run(tmp_path, "tokens", "create", u24 + ".desk", "--ttl", "7d", deps={"store": store}, capsys=capsys)[0] == 0
    assert run(tmp_path, "tokens", "create", u25 + ".desk", "--ttl", "7d", deps={"store": store}, capsys=capsys)[0] == 2
    code, out, _ = run(tmp_path, "tokens", "audit", "--user", u24, "--json", deps={"store": store}, capsys=capsys)
    assert code == 0 and json.loads(out.out)[0]["name"] == u24 + ".desk"
    assert run(tmp_path, "tokens", "audit", "--user", u25, "--json", deps={"store": store}, capsys=capsys)[0] == 2


def test_one_shared_validator():
    assert T.NAME_RE.pattern == r"^" + T.USER_RE.pattern[1:-2] + r"\.desk\Z" and T.USER_PART in T.USER_RE.pattern


# (h) deny-list
@pytest.mark.parametrize("n", ["SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "OPENSSL_CONF", "JAVA_TOOL_OPTIONS",
                               "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "ZDOTDIR", "BASH_ENV", "ENV", "NODE_OPTIONS", "PYTHONSTARTUP", "PERL5OPT",
                               "RUBYOPT", "GIT_SSL_CAINFO", "ssl_cert_file", "NODE_EXTRA_CA_CERTS", "OPENSSL_MODULES", "OPENSSL_ENGINES",
                               "GCONV_PATH", "LOCPATH", "NLSPATH", "HOSTALIASES", "RES_OPTIONS", "MALLOC_CONF", "PROMPT_COMMAND", "PS4",
                               "BASHOPTS", "SHELLOPTS", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_DATA_DIRS", "CLASSPATH", "JAVA_HOME",
                               "NPM_CONFIG_USERCONFIG", "NPM_CONFIG_REGISTRY", "PIP_INDEX_URL", "PIP_CONFIG_FILE", "UV_INDEX_URL",
                               "CARGO_HOME", "GOFLAGS", "GOPROXY", "COMSPEC", "TERMINFO", "TERMINFO_DIRS", "MANPATH", "EDITOR", "VISUAL",
                               "PAGER", "GREP_OPTIONS", "LESSOPEN", "CURL_HOME", "WGETRC", "KRB5_CONFIG", "KRB5CCNAME", "SSLKEYLOGFILE",
                               "OPENAI_API_BASE", "ANTHROPIC_BASE_URL", "LD_PRELOAD", "NODE_PATH", "JAVA_OPTS"])
def test_deny_list_extended(tmp_path, n):
    with pytest.raises(ConfigError):
        S.Settings(tmp_path).set("host.analyst.credential_env", n)


@pytest.mark.parametrize("n", ["GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENERATIVE_AI_API_KEY", "ANTHROPIC_API_KEY",
                               "OPENAI_API_KEY", "GEMINI_API_KEY", "google_api_key", "GOGGLES_KEY", "LESSON_KEY"])
def test_typical_credential_names_are_allowed(tmp_path, n):
    st = S.Settings(tmp_path)
    st.set("host.analyst.credential_env", n)


@pytest.mark.parametrize("n", ["CGO_ENABLED", "GOROOT", "GOTOOLCHAIN", "LESSCLOSE", "LESSHISTFILE", "LESS", "lessopen"])
def test_go_and_less_injection_names_stay_denied(tmp_path, n):
    with pytest.raises(ConfigError):
        S.Settings(tmp_path).set("host.analyst.credential_env", n)
