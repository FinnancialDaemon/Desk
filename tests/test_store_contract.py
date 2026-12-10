"""One contract for the in-memory and the PostgreSQL store (the PG leg skips without DESK_TEST_PG_DSN)."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from memstore import MemStore
from desk.store import PgStore

T0 = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(params=["mem", "pg"])
def store(request):
    if request.param == "mem":
        return MemStore()
    dsn, schema, _ = request.getfixturevalue("pgschema")
    return PgStore(dsn, schema)


def test_admit_submission_quota_idempotency_and_window(store):
    r, a = store.admit_submission("amy.desk", "AAPL", T0, 2, T0 - timedelta(hours=24))
    assert r == "created"
    assert store.admit_submission("amy.desk", "AAPL", T0, 2, T0 - timedelta(hours=24)) == ("existing", a)   # idempotent, no quota used
    assert store.admit_submission("amy.desk", "MSFT", T0, 2, T0 - timedelta(hours=24))[0] == "created"
    assert store.admit_submission("amy.desk", "NVDA", T0, 2, T0 - timedelta(hours=24)) == ("over_quota", None)
    assert store.admit_submission("bob.desk", "NVDA", T0, 2, T0 - timedelta(hours=24))[0] == "created"      # per token
    assert store.admit_submission("amy.desk", "NVDA", T0 + timedelta(hours=30), 2, T0 + timedelta(hours=6))[0] == "created"   # window moved


def test_get_submission_is_filtered_by_token(store):
    _, sid = store.admit_submission("amy.desk", "AAPL", T0, 5, T0 - timedelta(days=1))
    assert store.get_submission(sid, "amy.desk")["state"] == "queued"
    assert store.get_submission(sid, "bob.desk") is None
    assert store.get_submission(str(uuid.uuid4()), "amy.desk") is None
    assert store.get_submission("not-a-uuid", "amy.desk") is None
    assert store.get_submission(sid)["token_name"] == "amy.desk"


def test_submission_state_updates_and_queue(store):
    _, sid = store.admit_submission("amy.desk", "AAPL", T0, 5, T0 - timedelta(days=1))
    assert store.queued_submissions(10) == [{"submission_id": sid, "symbol": "AAPL"}]
    store.set_submission(sid, "approved", {"feedback": ["ok"]}, "th-1", "p" * 8)
    s = store.get_submission(sid)
    assert (s["state"], s["result"], s["thesis_id"]) == ("approved", {"feedback": ["ok"]}, "th-1")
    assert store.queued_submissions(10) == []


def test_runs_usage_processed_dry(store):
    rid = str(uuid.uuid4())
    assert not store.has_dry_run()
    store.insert_run(rid, "dry", T0, "ph")
    store.add_usage(rid, "analyst", "system", "va", "c1", 10, 5, Decimal("1.25"), T0)
    store.add_usage(rid, "counsel", "system", "vb", "c1", None, None, Decimal("0.5"), T0 + timedelta(days=1))
    assert store.usage_sum("system", "va", T0) == Decimal("1.25")
    assert store.usage_sum("system", "vb", T0) == Decimal("0.5")
    assert store.usage_sum("system", "vb", T0 + timedelta(days=2)) == 0
    assert store.run_usage_sum(rid) == Decimal("1.75")
    store.add_dry_figure(rid, "system", "va", "analyst", 3, Decimal("1"), Decimal("2"))
    store.finish_run(rid, T0, True, "unmetered_host", 3, 0, 0)
    assert not store.has_dry_run()                       # a refused or stopped dry run is not a dry run
    hosts = {"analyst": {"host": "claude", "kind": "agent", "vendor": "va", "workdir_hash": "ab" * 32}}
    store.set_run_hosts(rid, hosts)
    assert store.get_run(rid)["hosts"] == hosts
    store.finish_run(rid, T0, True, "done", 3, 0, 0)
    assert store.has_dry_run() and store.get_run(rid)["stop_reason"] == "done"
    assert store.latest_dry_figures()[0]["p95_cost"] == Decimal("2")
    store.mark_processed("scr-1", "ph", rid, "approved")
    store.mark_processed("scr-1", "ph", rid, "other")        # first wins
    assert store.processed_refs("ph") == {"scr-1"} and store.processed_refs("other") == set()


def test_tokens(store):
    row = {"id": "a" * 16, "name": "amy.desk", "scopes": ["submit"], "secret_sha256": "x", "created_at": T0, "expires_at": T0 + timedelta(days=1), "revoked_at": None}
    store.insert_token(row)
    assert store.get_token("a" * 16)["name"] == "amy.desk" and store.name_taken("amy.desk") and store.count_submit_tokens() == 1
    store.revoke_token("a" * 16, T0)
    assert store.count_submit_tokens() == 0 and store.get_token("a" * 16)["revoked_at"] == T0 and store.name_taken("amy.desk")
