"""Runs INSIDE the Registrar venv (read-only use of the Registrar repo): rebuilds the Hub TEST database from empty, then ingests every
bundle file in <desk dir>/outbox with Registrar-Hub's own ingest and prints a JSON report. Usage:
  Registrar/.venv/bin/python tests/hub_e2e_driver.py <registrar repo> <pg.env file> <desk dir>
Only REGISTRAR_TEST_HUB_OWNER_DSN and the ingest role REGISTRAR_TEST_HUB_FILER_DSN (Hub role-level custody; falls back to
..._APP_DSN for an older Registrar) from the env file are used."""
import json
import sys
from pathlib import Path

repo, envfile, desk = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path[:0] = [str(repo / "src"), str(repo / "tests" / "registrar")]
dsn = dict(l.strip().split("=", 1) for l in envfile.read_text().splitlines() if "=" in l)
owner = dsn["REGISTRAR_TEST_HUB_OWNER_DSN"]
app = dsn.get("REGISTRAR_TEST_HUB_FILER_DSN") or dsn["REGISTRAR_TEST_HUB_APP_DSN"]
assert owner.rstrip("/").endswith("registrar_hub_test"), "refusing to touch any database but registrar_hub_test"

import psycopg  # noqa: E402
import hub_helpers as H  # noqa: E402
from registrar import clock, hub_ingest, hub_settings, plane  # noqa: E402
from registrar.migrate import migrate  # noqa: E402

with psycopg.connect(owner, autocommit=True) as c:
    c.execute("DROP SCHEMA IF EXISTS registrar CASCADE")
    c.execute("DROP SCHEMA IF EXISTS predictor CASCADE")
migrate(owner, "hub")
plane.use("hub")
hub_settings.set_value(owner, "max_filing_lag_sessions", "2")
hub_settings.set_value(owner, "calendar_symbol", "SPY")
with clock.frozen(H.RECEIVED):
    results = hub_ingest.ingest_dir(app, desk, H.calendar(), now=H.RECEIVED)
with psycopg.connect(owner, autocommit=True) as c:
    q = lambda s: c.execute(s).fetchall()  # noqa: E731
    report = {"results": [{"file": r.file, "result": r.result, "reason": r.reason} for r in results],
              "idea": q("SELECT idea_id, origin, visibility FROM registrar.idea ORDER BY idea_id"),
              "draft": q("SELECT count(*) FROM registrar.draft")[0][0], "verdict": q("SELECT count(*) FROM registrar.verdict")[0][0],
              "thesis_version": q("SELECT count(*) FROM registrar.thesis_version")[0][0],
              "events": q("SELECT thesis_id, kind FROM registrar.thesis_event ORDER BY thesis_id, kind"),
              "rejections": q("SELECT reason FROM registrar.rejection")}
print(json.dumps(report, default=str))
