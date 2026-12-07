import json

import pytest

from desk import cli
from desk.clock import FakeClock
from fakes import FakeHost
from fixtures import PROFILE_RAW, FakeSource
from memstore import MemStore
from rig import NOW
from test_settings_profile import FULL


def run(tmp_path, *argv, deps=None, capsys=None):
    d = {"store": MemStore(), "clock": FakeClock(NOW), **(deps or {})}
    code = cli.main(["--home", str(tmp_path), *argv], d)
    out = capsys.readouterr() if capsys else None
    return code, out, d


def test_settings_set_show_and_unset_listing(tmp_path, capsys):
    code, out, d = run(tmp_path, "settings", "set", "quota_per_user", "3", capsys=capsys)
    assert code == 0
    code, out, _ = run(tmp_path, "settings", "show", capsys=capsys)
    shown = json.loads(out.out)
    assert shown["set"] == {"quota_per_user": 3} and "per_run_cap" in shown["missing_for_run"]
    code, out, _ = run(tmp_path, "settings", "set", "per_run_cap", "1.5", capsys=capsys)
    assert run(tmp_path, "settings", "set", "per_run_cap", "x", capsys=capsys)[0] == 2
    assert run(tmp_path, "settings", "set", "nope", "1", capsys=capsys)[0] == 2
    code, out, _ = run(tmp_path, "settings", "check", deps={"store": MemStore()}, capsys=capsys)
    assert code == 4 and "unset for a run" in out.err or "no_dry_run" in out.err


def test_profile_commands(tmp_path, capsys):
    f = tmp_path / "p.json"; f.write_text(json.dumps(PROFILE_RAW))
    code, out, _ = run(tmp_path, "profile", "set", str(f), capsys=capsys)
    h = out.out.strip()
    assert code == 0 and len(h) == 64
    assert run(tmp_path, "profile", "show", capsys=capsys)[0] == 4
    assert run(tmp_path, "profile", "use", h, capsys=capsys)[0] == 0
    code, out, _ = run(tmp_path, "profile", "show", capsys=capsys)
    assert code == 0 and json.loads(out.out)["hash"] == h
    f.write_text(json.dumps({"text_max_chars": 1}))
    assert run(tmp_path, "profile", "set", str(f), capsys=capsys)[0] == 2


def test_tokens_require_ttl_and_never_store_the_secret(tmp_path, capsys):
    store = MemStore()
    assert run(tmp_path, "tokens", "create", "amy.desk", deps={"store": store}, capsys=capsys)[0] == 2           # --ttl is required
    code, out, _ = run(tmp_path, "tokens", "create", "amy.desk", "--ttl", "7d", deps={"store": store}, capsys=capsys)
    assert code == 4 and "no_dry_run" in out.err                                                                 # admission refuses without a dry run
    assert not store.tokens


def test_run_refusals_exit_4_and_name_what_is_missing(tmp_path, capsys):
    code, out, _ = run(tmp_path, "run", capsys=capsys)
    assert code == 4 and "missing_setting:analyst_host" in out.err and "host.analyst.command" not in out.err   # names what is missing
    deps = {"host": FakeHost({}), "source": FakeSource(), "started_by": "scheduler"}
    code, out, d = run(tmp_path, "run", deps=deps, capsys=capsys)
    assert code == 0 or code == 4
    res = json.loads(out.out)
    assert res["stop_reason"] == "no_profile" and code == 4
    code, out, _ = run(tmp_path, "run", "--dry-run", "--sample", "1", deps=deps, capsys=capsys)
    assert code == 4 and "dry_run_owner_only" in out.err


def test_submissions_and_runs_views_show_no_user_text(tmp_path, capsys):
    store = MemStore()
    from datetime import timedelta
    sid = store.admit_submission("amy.desk", "AAPL", NOW, 5, NOW - timedelta(days=1))[1]
    code, out, _ = run(tmp_path, "submissions", "list", deps={"store": store}, capsys=capsys)
    assert code == 0 and "amy.desk" in out.out and "AAPL" in out.out
    code, out, _ = run(tmp_path, "submissions", "show", sid, deps={"store": store}, capsys=capsys)
    assert code == 0 and set(json.loads(out.out)) == {"submission_id", "token_name", "symbol", "state", "received_at"}
    assert run(tmp_path, "submissions", "show", "nope", deps={"store": store}, capsys=capsys)[0] == 2
    assert run(tmp_path, "runs", "list", deps={"store": store}, capsys=capsys)[0] == 0


def test_the_cli_has_no_default_for_any_owner_number():
    from desk import settings
    import inspect
    assert "default" not in inspect.getsource(settings.Settings.set)
