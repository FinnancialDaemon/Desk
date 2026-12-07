"""The PG leg of the intake: two real connections post at the limit; exactly one is admitted (one transaction, advisory lock)."""
import threading
from datetime import datetime, timedelta, timezone

from desk.store import PgStore

NOW = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


def test_parallel_admit_at_limit_admits_exactly_one(pgschema):
    dsn, schema, _ = pgschema
    results, gate = [], threading.Barrier(8)

    def go(i):
        s = PgStore(dsn, schema)
        gate.wait()
        results.append(s.admit_submission("amy.desk", f"S{i}", NOW, 1, NOW - timedelta(days=1))[0])

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(results) == ["created"] + ["over_quota"] * 7
