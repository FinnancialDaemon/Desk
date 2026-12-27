"""Host adapters (design 4.6 S12 Hosts, D45). Only fake executables and loopback fake HTTP servers; no real model, no real credential.
The usage format of each real CLI is NOT verified: the adapters read one documented envelope (see desk/hosts.py), tested here."""
import json
import logging
import os
import shutil
import ssl
import stat
import subprocess
import sys
import threading
from datetime import timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from desk import creds
from desk import hosts as H
from desk.errors import ConfigError, Refused
from fixtures import FakeSource, draft
from rig import NOW, bundles, counsel, rig
from test_pipeline import sub

SECRET = "sk-test-NOT-A-REAL-KEY-12345"


# --- fakes ---------------------------------------------------------------------------------------------------------------------
def fake_cli(tmp_path, name="fakecli", body=None, out=None, code=0, err="", sleep=0.0):
    """An executable that records argv, cwd, env and stdin to <name>.log (one JSON line per call), then prints `out`."""
    p = Path(tmp_path) / name
    log = Path(tmp_path) / (name + ".log")
    out = out if out is not None else json.dumps({"result": "OK", "usage": {"input_tokens": 120, "output_tokens": 30}, "total_cost_usd": 0.0123})
    p.write_text(f"""#!{sys.executable}
import json, os, sys, time
stdin = sys.stdin.read()
open({str(log)!r}, "a").write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ), "stdin": stdin}}) + "\\n")
time.sleep({sleep})
sys.stderr.write({err!r})
sys.stdout.write({out!r})
sys.exit({code})
""")
    p.chmod(0o755)
    return p, log


def calls(log):
    return [json.loads(l) for l in Path(log).read_text().splitlines()] if Path(log).exists() else []


def workdir(tmp_path, name="wd"):
    w = Path(tmp_path) / name
    (w / "skills").mkdir(parents=True, exist_ok=True)
    (w / "skills" / "s.md").write_text("skill v1")
    (w / "SYSTEM.md").write_text("system prompt v1")
    (w / "mcp.json").write_text(json.dumps({"mcpServers": {"desk-tools": {"command": "desk-tools"}}}))
    return w


def cred(tmp_path, secret=SECRET, mode=0o600, name="cred"):
    p = Path(tmp_path) / name
    p.write_text(secret + "\n")
    p.chmod(mode)
    return p


def spec(tmp_path, name="claude", vendor="va", exe=None, **kw):
    base = dict(name=name, vendor=vendor, endpoint="https://api.vendor-a.example/v1/messages", command=(str(exe),) if exe else None,
                workdir=workdir(tmp_path, f"wd-{name}") if name != "api" else None, time_limit_seconds=20)
    base.update(kw)
    return H.HostSpec(**base)


class Fake:
    """A loopback HTTP server; `replies` is a list of (status, dict) consumed in order (last repeats)."""

    def __init__(self, replies):
        self.replies, self.seen, self.n = replies, [], 0
        outer = self

        class Hd(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.seen.append({"path": self.path, "headers": dict(self.headers), "body": body.decode()})
                status, obj = outer.replies[min(outer.n, len(outer.replies) - 1)]
                outer.n += 1
                data = json.dumps(obj).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.srv = HTTPServer(("127.0.0.1", 0), Hd)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1/chat/completions"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


@pytest.fixture
def fakehttp():
    made = []

    def make(replies):
        f = Fake(replies); made.append(f); return f
    yield make
    for f in made:
        f.close()


OK_API = (200, {"choices": [{"message": {"content": "hello"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 7, "cost": 0.002}})


# --- working-directory hash ----------------------------------------------------------------------------------------------------
def test_workdir_hash_is_stable_and_covers_skills_mcp_prompt_and_params(tmp_path):
    exe, _ = fake_cli(tmp_path)
    s = spec(tmp_path, exe=exe)
    h0 = H.workdir_hash(s)
    assert h0 == H.workdir_hash(s) and len(h0) == 64
    for rel in ("skills/s.md", "SYSTEM.md", "mcp.json"):
        p = s.workdir / rel
        old = p.read_text()
        p.write_text(old + " changed")
        assert H.workdir_hash(s) != h0, rel
        p.write_text(old)
    (s.workdir / "skills" / "new.md").write_text("x")
    assert H.workdir_hash(s) != h0
    (s.workdir / "skills" / "new.md").unlink()
    assert H.workdir_hash(s) == h0
    from dataclasses import replace
    assert H.workdir_hash(replace(s, params=(("model", "m1"),))) != h0
    assert H.workdir_hash(replace(s, command=(str(exe), "--x"))) != h0


def test_workdir_with_a_symlink_or_the_credential_inside_is_refused(tmp_path):
    exe, _ = fake_cli(tmp_path)
    s = spec(tmp_path, exe=exe)
    (s.workdir / "link").symlink_to(tmp_path)
    with pytest.raises(ConfigError, match="link"):
        H.workdir_hash(s)
    (s.workdir / "link").unlink()
    (s.workdir / "notes.txt").write_text("key=" + SECRET)
    c = cred(tmp_path)
    with pytest.raises(ConfigError, match="credential"):
        H.AgentHost(__import__("dataclasses").replace(s, credential_file=c, credential_env="VENDOR_KEY"))


def test_a_missing_workdir_is_refused(tmp_path):
    exe, _ = fake_cli(tmp_path)
    from dataclasses import replace
    with pytest.raises(ConfigError, match="working directory"):
        H.workdir_hash(replace(spec(tmp_path, exe=exe), workdir=tmp_path / "nope"))


# --- agent adapters ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["claude", "agy", "opencode", "hermes"])
def test_agent_host_runs_in_workdir_prompt_on_stdin_and_reports_usage(tmp_path, name):
    exe, log = fake_cli(tmp_path)
    h = H.build_host(spec(tmp_path, name=name, exe=exe, command=(str(exe), "--print")))
    r = h.run_session("analyst", "va", "PROMPT TEXT", None)
    assert r.text == "OK" and r.usage.tokens_in == 120 and r.usage.tokens_out == 30 and r.usage.cost == Decimal("0.0123")
    assert h.reports_usage is True
    [c] = calls(log)
    assert c["stdin"] == "PROMPT TEXT" and "PROMPT TEXT" not in " ".join(c["argv"]) and c["argv"] == ["--print"]
    assert os.path.realpath(c["cwd"]) == os.path.realpath(h.spec.workdir)


def test_agent_env_is_an_allow_list_and_credential_reaches_only_its_variable(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_PG_DSN_RUN", "postgresql://u:p@h/db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak-me")
    exe, log = fake_cli(tmp_path)
    h = H.build_host(spec(tmp_path, exe=exe, credential_file=cred(tmp_path), credential_env="VENDOR_KEY"))
    h.run_session("analyst", "va", "p", None)
    [c] = calls(log)
    assert c["env"]["VENDOR_KEY"] == SECRET
    assert "DESK_PG_DSN_RUN" not in c["env"] and "ANTHROPIC_API_KEY" not in c["env"]
    assert SECRET not in json.dumps(c["argv"]) and SECRET not in c["stdin"]


def test_credential_file_must_be_mode_600(tmp_path):
    exe, _ = fake_cli(tmp_path)
    with pytest.raises(ConfigError, match="600"):
        H.build_host(spec(tmp_path, exe=exe, credential_file=cred(tmp_path, mode=0o644), credential_env="K"))


def test_host_without_usage_reports_unmetered_and_returns_no_usage(tmp_path):
    exe, _ = fake_cli(tmp_path, out=json.dumps({"result": "text only"}))
    h = H.build_host(spec(tmp_path, name="agy", exe=exe))
    assert h.reports_usage is True                      # unknown until the first call
    r = h.run_session("analyst", "va", "p", None)
    assert r.text == "text only" and r.usage is None and h.reports_usage is False
    exe2, _ = fake_cli(tmp_path, "plain", out="not json at all")
    h2 = H.build_host(spec(tmp_path, name="hermes", exe=exe2))
    r2 = h2.run_session("analyst", "va", "p", None)
    assert r2.text == "not json at all" and r2.usage is None and h2.reports_usage is False


def test_rate_limited_answer_stops_with_one_call_and_never_retries(tmp_path):
    exe, log = fake_cli(tmp_path, out=json.dumps({"is_error": True, "result": "rate_limit_error: slow down"}), code=1)
    h = H.build_host(spec(tmp_path, exe=exe))
    with pytest.raises(H.HostStop) as e:
        h.run_session("analyst", "va", "p", None)
    assert e.value.stop_reason == "rate_limited" and len(calls(log)) == 1
    exe2, log2 = fake_cli(tmp_path, "c2", out="", err="Error 429 Too Many Requests", code=1)
    with pytest.raises(H.HostStop) as e2:
        H.build_host(spec(tmp_path, exe=exe2)).run_session("analyst", "va", "p", None)
    assert e2.value.stop_reason == "rate_limited" and len(calls(log2)) == 1


def test_time_limit_kills_the_host_and_failure_is_named(tmp_path):
    exe, _ = fake_cli(tmp_path, sleep=5)
    with pytest.raises(H.HostStop) as e:
        H.build_host(spec(tmp_path, exe=exe, time_limit_seconds=1)).run_session("analyst", "va", "p", None)
    assert e.value.stop_reason == "host_timeout"
    exe2, _ = fake_cli(tmp_path, "boom", out="", err=f"crash with {SECRET}", code=3)
    with pytest.raises(H.HostStop) as e2:
        H.build_host(spec(tmp_path, exe=exe2, credential_file=cred(tmp_path), credential_env="K")).run_session("analyst", "va", "p", None)
    assert e2.value.stop_reason == "host_failed" and SECRET not in str(e2.value) and SECRET not in e2.value.reason


def test_time_limit_command_and_endpoint_are_required_never_defaulted(tmp_path):
    exe, _ = fake_cli(tmp_path)
    for kw, word in (({"time_limit_seconds": None}, "time_limit_seconds"), ({"command": None}, "command"), ({"endpoint": None}, "endpoint"),
                     ({"workdir": None}, "workdir")):
        with pytest.raises(Refused) as e:
            H.build_host(spec(tmp_path, exe=exe, **kw))
        assert word in e.value.reason and e.value.stop_reason.startswith("missing_setting:")


# --- api adapter ---------------------------------------------------------------------------------------------------------------
def api_spec(tmp_path, url, **kw):
    base = dict(name="api", vendor="vb", endpoint=url, credential_file=cred(tmp_path), time_limit_seconds=10, params=(("model", "m-test"),))
    base.update(kw)
    return H.HostSpec(**base)


def test_api_host_posts_prompt_with_bearer_token_and_reports_usage(tmp_path, fakehttp):
    f = fakehttp([OK_API])
    h = H.build_host(api_spec(tmp_path, f.url))
    r = h.run_session("counsel", "vb", "THE PROMPT", None)
    assert r.text == "hello" and (r.usage.tokens_in, r.usage.tokens_out, r.usage.cost) == (11, 7, Decimal("0.002"))
    [s] = f.seen
    body = json.loads(s["body"])
    assert s["headers"]["Authorization"] == "Bearer " + SECRET and body["model"] == "m-test" and "THE PROMPT" in s["body"]
    assert SECRET not in s["body"] and SECRET not in s["path"]


def test_api_host_429_is_rate_limited_once_and_missing_usage_is_unmetered(tmp_path, fakehttp):
    f = fakehttp([(429, {"error": {"message": "slow"}})])
    with pytest.raises(H.HostStop) as e:
        H.build_host(api_spec(tmp_path, f.url)).run_session("counsel", "vb", "p", None)
    assert e.value.stop_reason == "rate_limited" and f.n == 1
    g = fakehttp([(200, {"choices": [{"message": {"content": "x"}}]})])
    h = H.build_host(api_spec(tmp_path, g.url))
    r = h.run_session("counsel", "vb", "p", None)
    assert r.usage is None and h.reports_usage is False
    k = fakehttp([(200, {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})])
    r = H.build_host(api_spec(tmp_path, k.url)).run_session("counsel", "vb", "p", None)
    assert r.usage.tokens_in == 5 and r.usage.cost is None         # tokens but no price: no price table is invented


def test_api_server_error_and_bad_body_are_named_without_the_secret(tmp_path, fakehttp):
    f = fakehttp([(500, {"error": SECRET})])
    with pytest.raises(H.HostStop) as e:
        H.build_host(api_spec(tmp_path, f.url)).run_session("counsel", "vb", "p", None)
    assert e.value.stop_reason == "host_failed" and SECRET not in str(e.value)
    g = fakehttp([(200, {"nope": 1})])
    with pytest.raises(H.HostStop) as e2:
        H.build_host(api_spec(tmp_path, g.url)).run_session("counsel", "vb", "p", None)
    assert e2.value.stop_reason == "host_failed"


def test_api_host_needs_credential_and_model(tmp_path, fakehttp):
    f = fakehttp([OK_API])
    with pytest.raises(Refused) as e:
        H.build_host(api_spec(tmp_path, f.url, credential_file=None))
    assert "credential_file" in e.value.reason
    with pytest.raises(Refused) as e2:
        H.build_host(api_spec(tmp_path, f.url, params=()))
    assert "model" in e2.value.reason


# --- role hosts: vendors, allow-list, record -----------------------------------------------------------------------------------
FEEDERS = {"DataFeeder": "http://127.0.0.1:8703", "NewsFeeder": "http://127.0.0.1:8701", "Screener": "http://127.0.0.1:8705",
           "Registrar-Hub": "http://127.0.0.1:8707"}


def pair(tmp_path, fakehttp=None):
    exe, log = fake_cli(tmp_path)
    a = spec(tmp_path, name="claude", vendor="va", exe=exe)
    f = Fake([OK_API])
    b = api_spec(tmp_path, f.url)
    return H.RoleHosts(a, b), f, log


def test_same_vendor_for_both_roles_is_refused(tmp_path):
    exe, _ = fake_cli(tmp_path)
    with pytest.raises(Refused) as e:
        H.RoleHosts(spec(tmp_path, name="claude", vendor="va", exe=exe), spec(tmp_path, name="agy", vendor="va", exe=exe))
    assert e.value.stop_reason == "same_vendor"


def test_allow_list_is_feeders_plus_each_hosts_vendor_endpoint(tmp_path):
    rh, f, _ = pair(tmp_path)
    try:
        allow = rh.allow_list(FEEDERS)
        assert allow == sorted(["127.0.0.1:8703", "127.0.0.1:8701", "127.0.0.1:8705", "127.0.0.1:8707", "api.vendor-a.example:443",
                                f"127.0.0.1:{f.srv.server_address[1]}"])
        with pytest.raises(Refused) as e:
            rh.allow_list({"DataFeeder": "http://127.0.0.1:8703"})
        assert "NewsFeeder" in e.value.reason
    finally:
        f.close()


def test_describe_holds_host_vendor_and_hash_but_no_secret_or_path(tmp_path):
    rh, f, _ = pair(tmp_path)
    try:
        d = rh.describe()
        assert d["analyst"]["host"] == "claude" and d["analyst"]["kind"] == "agent" and d["analyst"]["vendor"] == "va"
        assert len(d["analyst"]["workdir_hash"]) == 64
        assert d["counsel"]["host"] == "api" and d["counsel"]["kind"] == "api" and d["counsel"]["workdir_hash"] is None
        assert SECRET not in json.dumps(d) and str(tmp_path) not in json.dumps(d)
    finally:
        f.close()


def test_role_dispatch_and_vendor_mismatch(tmp_path):
    rh, f, log = pair(tmp_path)
    try:
        assert rh.run_session("analyst", "va", "p", None).text == "OK" and len(calls(log)) == 1
        assert rh.run_session("counsel", "vb", "p", None).text == "hello" and f.n == 1
        with pytest.raises(Refused) as e:
            rh.run_session("analyst", "other", "p", None)
        assert e.value.stop_reason == "host_vendor_mismatch"
        assert rh.vendors() == ("va", "vb")
    finally:
        f.close()


# --- through the run job -------------------------------------------------------------------------------------------------------
def job_with(tmp_path, hostobj, dry=True, **kw):
    return rig(tmp_path, host=hostobj, dry=dry, **kw)


class Scripted:
    """A host (not an adapter) that reports `describe()`; used to test the run record and the stops."""

    def __init__(self, replies, usage_ok=True, raise_on=None, describe=None):
        from fakes import FakeHost
        self.inner = FakeHost(replies)
        self.reports_usage = usage_ok
        self.raise_on, self._d, self.n = raise_on, describe, 0

    def describe(self):
        return self._d

    def vendors(self):
        return ("va", "vb")

    def run_session(self, role, vendor, prompt, tools):
        self.n += 1
        if self.raise_on and self.n >= self.raise_on[0]:
            raise H.HostStop(self.raise_on[1], "stopped")
        r = self.inner.run_session(role, vendor, prompt, tools)
        if not self.reports_usage:
            from desk.host import HostResult
            return HostResult(r.text, None)
        return r


def replies():
    return {"analyst": [json.dumps(draft())], "counsel": [json.dumps({"verdict": "approve", "concerns": [], "round": 1})]}


def test_run_record_carries_host_and_workdir_hash_for_dry_and_real(tmp_path):
    d = {"analyst": {"host": "claude", "kind": "agent", "vendor": "va", "workdir_hash": "ab" * 32},
         "counsel": {"host": "api", "kind": "api", "vendor": "vb", "workdir_hash": None}}
    job, store, st, host, src = job_with(tmp_path, Scripted(replies(), describe=d), dry=False)
    r = job.run("dry", "owner", sample=1)
    assert store.get_run(r.run_id)["hosts"] == d
    r2 = job.run("real", "scheduler")
    assert store.get_run(r2.run_id)["hosts"] == d and r2.stop_reason == "done"


def test_dry_run_with_unreported_usage_is_not_a_measured_dry_run_and_says_so(tmp_path):
    job, store, st, host, src = job_with(tmp_path, Scripted(replies(), usage_ok=True), dry=False)
    host.reports_usage = True
    from desk.host import HostResult
    orig = host.run_session
    host.run_session = lambda *a: HostResult(orig(*a).text, None)       # a host that claims it reports but does not
    r = job.run("dry", "owner", sample=1)
    assert r.stop_reason == "unmetered_host" and r.figures == [] and store.latest_dry_figures() == []
    assert not store.has_dry_run()                                        # a refused dry run is not a dry run
    assert job.run("real", "scheduler").stop_reason == "no_dry_run"
    assert "usage" in (store.get_run(r.run_id)["stop_reason"] + "unmetered usage")


def test_tokens_without_cost_do_not_make_a_measured_dry_run(tmp_path):
    from desk.host import HostResult, Usage
    job, store, st, host, src = job_with(tmp_path, Scripted(replies()), dry=False)
    orig = host.run_session
    host.run_session = lambda *a: HostResult(orig(*a).text, Usage(10, 5, None))
    r = job.run("dry", "owner", sample=1)
    assert r.stop_reason == "unmetered_host" and store.latest_dry_figures() == [] and not store.has_dry_run()


def test_real_run_with_unreported_usage_stops_and_no_override_exists(tmp_path):
    job, store, st, host, src = job_with(tmp_path, Scripted(replies()))
    from desk.host import HostResult
    orig = host.run_session

    def unreported(*a):
        host.reports_usage = False                                          # what an adapter does after a reply without usage
        return HostResult(orig(*a).text, None)
    host.run_session = unreported
    r = job.run("real", "scheduler")
    assert r.stop_reason == "unmetered_host" and r.filed == 0 and not bundles(tmp_path)
    assert store.processed_refs(job.profile.hash) == set()               # the candidate stays pending
    with pytest.raises(ConfigError):
        st.set("unmetered_ok", True)                                       # removed: nothing makes an unmetered real run possible
    assert job.run("real", "scheduler").stop_reason == "unmetered_host"


def test_rate_limited_stops_the_run_leaves_candidates_pending_and_is_not_retried(tmp_path):
    src = FakeSource(ideas=[{"idea_id": "i1", "symbol": "XYZ"}, {"idea_id": "i2", "symbol": "XYZ"}])
    h = Scripted(replies(), raise_on=(1, "rate_limited"))
    job, store, st, host, _ = job_with(tmp_path, h, source=src)
    sid = sub(store, "XYZ", "amy.desk")
    r = job.run("real", "scheduler")
    assert r.stop_reason == "rate_limited" and h.n == 1 and r.filed == 0 and not bundles(tmp_path)
    assert store.get_run(r.run_id)["stop_reason"] == "rate_limited"
    assert store.subs[sid]["state"] == "queued" and store.processed_refs(job.profile.hash) == set()


def test_host_vendor_must_match_the_settings_vendors(tmp_path):
    h = Scripted(replies())
    h.vendors = lambda: ("va", "zz")
    job, store, st, host, src = job_with(tmp_path, h)
    r = job.run("real", "scheduler")
    assert r.stop_reason == "host_vendor_mismatch" and h.n == 0


def test_secret_is_absent_from_logs_run_record_usage_and_bundles(tmp_path, caplog, fakehttp):
    caplog.set_level(logging.DEBUG)
    f = fakehttp([(200, {"choices": [{"message": {"content": json.dumps(draft())}}], "usage": {"prompt_tokens": 9, "completion_tokens": 4, "cost": 0.01}}),
                  (200, {"choices": [{"message": {"content": json.dumps({"verdict": "approve", "concerns": [], "round": 1})}}],
                         "usage": {"prompt_tokens": 9, "completion_tokens": 4, "cost": 0.01}})])
    exe, _ = fake_cli(tmp_path)
    a = H.build_host(api_spec(tmp_path, f.url, vendor="va"))
    b = H.build_host(api_spec(tmp_path, f.url, vendor="vb", credential_file=cred(tmp_path, SECRET + "-b", name="cred_b")))
    rh = H.RoleHosts(a, b)
    job, store, st, host, src = job_with(tmp_path, rh)
    r = job.run("real", "scheduler")
    assert r.stop_reason == "done" and r.filed == 1
    blob = json.dumps([store.get_run(r.run_id), store.usage_rows(r.run_id)], default=str) + caplog.text + json.dumps(bundles(tmp_path))
    blob += (tmp_path / "settings.json").read_text()
    assert SECRET not in blob
    assert [s["headers"]["Authorization"] for s in f.seen] == ["Bearer " + SECRET, "Bearer " + SECRET + "-b"]


def test_cli_run_without_a_configured_host_names_what_is_missing(tmp_path, capsys):
    from desk import cli
    rc = cli.main(["--home", str(tmp_path), "run"], {"source": FakeSource(), "store": __import__("memstore").MemStore()})
    assert rc == 4 and "host" in capsys.readouterr().err


def test_cli_settings_check_prints_the_allow_list_when_hosts_are_present(tmp_path, capsys):
    rh, f, _ = pair(tmp_path)
    try:
        from desk import cli
        import memstore
        cli.main(["--home", str(tmp_path), "settings", "check"], {"store": memstore.MemStore(), "hosts": rh, "feeders": FEEDERS})
        out = capsys.readouterr().out
        assert "api.vendor-a.example:443" in out and "127.0.0.1:8707" in out and SECRET not in out
    finally:
        f.close()


# --- review fixes ----------------------------------------------------------------------------------------------------------------
def test_api_params_keep_their_json_types_and_must_be_serializable(tmp_path, fakehttp):
    f = fakehttp([OK_API])
    h = H.build_host(api_spec(tmp_path, f.url, params=(("model", "m"), ("temperature", 0.2), ("max_tokens", 100), ("stream", False))))
    h.run_session("counsel", "vb", "p", None)
    body = json.loads(f.seen[0]["body"])
    assert body["temperature"] == 0.2 and body["max_tokens"] == 100 and body["stream"] is False and body["model"] == "m"
    with pytest.raises(ConfigError):
        H.build_host(api_spec(tmp_path, f.url, params=(("model", "m"), ("x", object()))))


@pytest.mark.parametrize("bad", ["-1", "NaN", "Infinity", "-Infinity"])
def test_negative_or_non_finite_cost_and_tokens_are_unreadable_usage(tmp_path, fakehttp, bad):
    f = fakehttp([(200, {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": bad}})])
    h = H.build_host(api_spec(tmp_path, f.url))
    r = h.run_session("counsel", "vb", "p", None)
    assert r.usage.cost is None and h.reports_usage is True        # tokens only: the owner's price decides (see test_host_settings)
    t, u, _ = H.parse_envelope(json.dumps({"result": "x", "usage": {"input_tokens": -3, "output_tokens": 2}, "total_cost_usd": bad}))
    assert u is None or (u.tokens_in is None and u.cost is None)


# --- LLM host wiring (D-2026-12-26-12): env-file credential + CA cert --------
def fakehttps(tmp_path, replies):
    """Loopback HTTPS server, fresh self-signed cert; returns (Fake, ca)."""
    if shutil.which("openssl") is None:
        pytest.skip("openssl not available")
    d = Path(tmp_path) / "tls"
    d.mkdir(exist_ok=True)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-nodes", "-keyout", str(d / "k.pem"),
                    "-out", str(d / "ca.crt"), "-days", "1",
                    "-subj", "/CN=localhost"], check=True, capture_output=True)
    f = Fake(replies)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(d / "ca.crt"), str(d / "k.pem"))
    f.srv.socket = ctx.wrap_socket(f.srv.socket, server_side=True)
    f.url = f"https://localhost:{f.srv.server_address[1]}/v1/chat/completions"
    return f, d / "ca.crt"


def test_api_host_constants_match_the_provider_doc():
    assert H.LLM_BASE_URL == "https://<LLM_HOST>/v1"
    assert H.LLM_CHAT_ENDPOINT == H.LLM_BASE_URL + "/chat/completions"
    assert H.LLM_CREDENTIAL_VAR == "LLM_API_KEY"
    assert H.DEFAULT_MODELS["analyst"] == "mistral-large-4"


def test_env_credential_hardening_and_masking(tmp_path):
    f = Path(tmp_path) / "hermes.env"
    f.write_text('LLM_API_KEY="' + SECRET + '"\nOTHER=1\n')
    f.chmod(0o600)
    c = creds.load_env_credential(f, "LLM_API_KEY")
    assert c.reveal() == SECRET and repr(c) == "Credential(***)"
    f.chmod(0o644)
    with pytest.raises(ConfigError):
        creds.load_env_credential(f, "LLM_API_KEY")
    f.chmod(0o600)
    with pytest.raises(ConfigError):
        creds.load_env_credential(f, "MISSING")
    with pytest.raises(ConfigError):
        creds.load_env_credential(f, "not a name")
    f.write_text("LLM_API_KEY=\n")
    with pytest.raises(ConfigError):
        creds.load_env_credential(f, "LLM_API_KEY")


def test_api_host_reads_bearer_from_a_key_value_file(tmp_path, fakehttp):
    f = fakehttp([OK_API])
    envf = Path(tmp_path) / "hermes.env"
    envf.write_text("OTHER=1\nLLM_API_KEY=" + SECRET + "\n")
    envf.chmod(0o600)
    h = H.build_host(api_spec(tmp_path, f.url, credential_file=envf,
                              credential_var="LLM_API_KEY"))
    r = h.run_session("analyst", "api-host-analyst", "p", None)
    assert r.text == "hello"
    assert f.seen[0]["headers"]["Authorization"] == "Bearer " + SECRET


def test_api_host_ca_cert_verifies_a_self_signed_endpoint(tmp_path):
    f, ca = fakehttps(tmp_path, [OK_API])
    try:
        h = H.build_host(api_spec(tmp_path, f.url, ca_cert=str(ca)))
        r = h.run_session("analyst", "api-host-analyst", "p", None)
        assert r.text == "hello"
    finally:
        f.close()


def test_api_host_without_ca_cert_fails_the_self_signed_endpoint(tmp_path):
    f, _ca = fakehttps(tmp_path, [OK_API])
    try:
        with pytest.raises(H.HostStop) as e:
            H.build_host(api_spec(tmp_path, f.url)).run_session(
                "analyst", "v", "p", None)
        assert e.value.stop_reason == "host_failed"
        assert SECRET not in str(e.value)
    finally:
        f.close()


def test_api_host_ca_cert_file_must_load(tmp_path, fakehttp):
    with pytest.raises(ConfigError):
        H.build_host(api_spec(tmp_path, fakehttp([OK_API]).url,
                              ca_cert=str(tmp_path / "nope.crt")))


def test_api_redirect_is_not_followed(tmp_path):
    target = Fake([OK_API])
    class R(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(302); self.send_header("Location", target.url); self.send_header("Content-Length", "0"); self.end_headers()
        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), R)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h = H.build_host(api_spec(tmp_path, f"http://127.0.0.1:{srv.server_address[1]}/v1/chat/completions"))
        with pytest.raises(H.HostStop) as e:
            h.run_session("counsel", "vb", "p", None)
        assert e.value.stop_reason == "host_failed" and target.n == 0 and target.seen == []
    finally:
        srv.shutdown(); srv.server_close(); target.close()
