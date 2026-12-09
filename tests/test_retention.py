"""desk submissions prune: the retention number is the owner's (desk.md section 3, O4). Unset: refuse and delete nothing."""
from datetime import datetime, timedelta, timezone

import pytest

from desk import cli, retention, settings as S
from desk.clock import FakeClock
from desk.errors import Refused
from desk.store import PgStore
from memstore import MemStore

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(params=["mem", "pg"])
def store(request):
    if request.param == "mem":
        return MemStore()
    dsn, schema, _ = request.getfixturevalue("pgschema")
    return PgStore(dsn, schema)


def add(store, tok, sym, age_days, state):
    _, sid = store.admit_submission(tok, sym, NOW - timedelta(days=age_days), 99, NOW - timedelta(days=500))
    if state != "queued":
        store.set_submission(sid, state, {"feedback": []})
    return sid


def settings(tmp_path, **kw):
    st = S.Settings(tmp_path)
    for k, v in kw.items():
        st.set(k, v)
    return st


def test_unset_retention_refuses_and_deletes_nothing(store, tmp_path):
    add(store, "amy.desk", "AAA", 400, "approved")
    with pytest.raises(Refused) as e:
        retention.prune(settings(tmp_path, quota_window_hours=24), store, NOW)
    assert e.value.stop_reason == "missing_setting:retention_days" and len(store.list_submissions()) == 1


def test_unset_quota_window_refuses_too(store, tmp_path):
    with pytest.raises(Refused) as e:
        retention.prune(settings(tmp_path, retention_days=30), store, NOW)
    assert e.value.stop_reason == "missing_setting:quota_window_hours"


def test_deletes_only_finished_rows_older_than_retention(store, tmp_path):
    old_done = add(store, "amy.desk", "AAA", 40, "approved")
    old_rej = add(store, "amy.desk", "BBB", 31, "rejected")
    old_queued = add(store, "bob.desk", "CCC", 90, "queued")
    old_analyzing = add(store, "bob.desk", "DDD", 90, "analyzing")
    fresh = add(store, "bob.desk", "EEE", 5, "approved")
    n = retention.prune(settings(tmp_path, retention_days=30, quota_window_hours=24), store, NOW)
    assert n == 2
    left = {r["submission_id"] for r in store.list_submissions()}
    assert left == {old_queued, old_analyzing, fresh} and not {old_done, old_rej} & left


def test_never_deletes_inside_the_quota_window(store, tmp_path):
    inside = add(store, "amy.desk", "AAA", 10, "approved")
    st = settings(tmp_path, retention_days=1, quota_window_hours=24 * 20)       # window 20 days > retention 1 day
    assert retention.prune(st, store, NOW) == 0
    assert [r["submission_id"] for r in store.list_submissions()] == [inside]


def test_dry_run_counts_without_deleting(store, tmp_path):
    add(store, "amy.desk", "AAA", 40, "approved")
    assert retention.prune(settings(tmp_path, retention_days=30, quota_window_hours=24), store, NOW, dry_run=True) == 1
    assert len(store.list_submissions()) == 1


def test_cli_prune(tmp_path, capsys):
    store = MemStore(); add(store, "amy.desk", "AAA", 40, "approved")
    deps = {"store": store, "clock": FakeClock(NOW)}
    assert cli.main(["--home", str(tmp_path), "submissions", "prune"], deps) == 4
    assert "retention_days" in capsys.readouterr().err and len(store.list_submissions()) == 1
    capsys.readouterr()
    cli.main(["--home", str(tmp_path), "settings", "set", "retention_days", "30"], deps)
    cli.main(["--home", str(tmp_path), "settings", "set", "quota_window_hours", "24"], deps)
    capsys.readouterr()
    assert cli.main(["--home", str(tmp_path), "submissions", "prune", "--dry-run"], deps) == 0
    assert capsys.readouterr().out.strip() == "would delete 1"
    assert cli.main(["--home", str(tmp_path), "submissions", "prune"], deps) == 0
    assert capsys.readouterr().out.strip() == "deleted 1" and not store.list_submissions()
