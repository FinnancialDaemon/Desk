"""The run job over the real PostgreSQL store (the in-memory twin is used in test_pipeline)."""
import json
from datetime import timedelta

from desk.store import PgStore
from fixtures import FakeSource
from rig import NOW, bundles, counsel, rig


def test_run_job_end_to_end_on_postgres(tmp_path, pgschema):
    dsn, schema, _ = pgschema
    store = PgStore(dsn, schema)
    sid = store.admit_submission("amy.desk", "XYZ", NOW, 5, NOW - timedelta(days=1))[1]
    job, _, st, host, src = rig(tmp_path, store=store, source=FakeSource(), counsel_replies=[counsel("approve", "reject")])
    res = job.run("real", "scheduler")
    assert (res.stop_reason, res.complete, res.filed) == ("done", True, 2)
    assert store.get_submission(sid)["state"] == "approved" and store.get_submission(sid)["result"]["untrusted"] is True
    run = store.get_run(res.run_id)
    assert (run["kind"], run["complete"], run["filed"], run["stop_reason"]) == ("real", True, 2, "done")
    assert store.processed_refs(job.profile.hash) == {f"sub:{sid}", "scr:i1"}
    assert store.run_usage_sum(res.run_id) == 4 and len(bundles(tmp_path)) == 2


def test_dry_run_on_postgres_writes_figures_and_marks_nothing(tmp_path, pgschema):
    dsn, schema, _ = pgschema
    store = PgStore(dsn, schema)
    job, _, st, host, src = rig(tmp_path, store=store, dry=False)
    res = job.run("dry", "owner", sample=1)
    figs = store.latest_dry_figures()
    assert {(f["pool"], f["role"]) for f in figs} == {("system", "analyst"), ("system", "counsel")} and store.processed_refs(job.profile.hash) == set()
    assert store.has_dry_run() and not bundles(tmp_path)
