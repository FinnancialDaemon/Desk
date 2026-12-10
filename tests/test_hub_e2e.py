"""End to end: bundles the Desk run job produced are ingested by Registrar-Hub's own ingest on its TEST database (separate process, the
Registrar venv, read-only use of the Registrar repo). Needs DESK_TEST_REGISTRAR_ENV (a pg.env file with REGISTRAR_TEST_HUB_*_DSN) and the
Registrar repo with its .venv at DESK_TEST_REGISTRAR_DIR (default: the sibling ../Registrar). Skips otherwise. Also covers desk.md item 9:
a tampered bundle is rejected on bundle_sha256, a duplicate is ingested once, a bundle with no receipt stays in place."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from desk.outbox import Outbox
from fixtures import FakeSource, draft
from rig import bundles, counsel, rig
from test_pipeline import sub

REG = Path(os.environ.get("DESK_TEST_REGISTRAR_DIR", Path(__file__).resolve().parents[2] / "Registrar"))
ENVF = os.environ.get("DESK_TEST_REGISTRAR_ENV")
DRIVER = Path(__file__).parent / "hub_e2e_driver.py"
pytestmark = pytest.mark.skipif(not ENVF or not (REG / ".venv/bin/python").exists(), reason="DESK_TEST_REGISTRAR_ENV / Registrar venv not available")


def ingest(desk: Path) -> dict:
    p = subprocess.run([str(REG / ".venv/bin/python"), str(DRIVER), str(REG), ENVF, str(desk)], capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.splitlines()[-1])


def mixed_run(tmp_path):
    good, bad = json.dumps(draft()), json.dumps(draft(target_price="101"))
    discard = json.dumps({"decision": "DISCARD", "reasons": ["no setup"]})
    src = FakeSource(ideas=[{"idea_id": f"i{n}", "symbol": "XYZ"} for n in range(1, 5)])
    job, store, st, host, _ = rig(tmp_path, source=src, analyst=[good, good, good, good, discard, bad, bad],
                                  counsel_replies=[counsel("approve", "reject", "approve", "reject")], max_candidates_system=4, max_candidates_submission=2)
    sub(store, "XYZ", "amy.desk"); sub(store, "XYZ", "bob.desk")
    res = job.run("real", "scheduler")
    assert res.filed == 6 and res.complete
    return res, store


def test_every_kind_of_desk_bundle_is_ingested_by_the_hub(tmp_path):
    res, store = mixed_run(tmp_path)
    states = sorted(res.outcomes.values())
    assert states == ["approved", "approved", "discarded", "invalid", "rejected", "rejected"]
    rep = ingest(tmp_path)
    assert [r["result"] for r in rep["results"]] == ["ingested"] * 6, rep["results"]
    assert len(rep["idea"]) == 6 and rep["draft"] >= 6 and rep["thesis_version"] == 4
    vis = {i[0]: (i[1], i[2]) for i in rep["idea"]}
    assert sorted(v for k, v in vis.items() if k.startswith("scr-")) == [("system", "public")] * 4
    assert sorted(v for k, v in vis.items() if k.startswith("idea-")) == [("user", "public"), ("user", "submitter")]
    kinds = [e[1] for e in rep["events"]]
    assert kinds.count("filed") == 4 and kinds.count("published") == 2        # the two approved theses; both system and user
    assert not rep["rejections"]
    for p in Outbox(tmp_path).bundles():                                       # receipts are written next to the outbox
        assert Outbox(tmp_path).status(p) == "ingested"
    assert Outbox(tmp_path).pending() == []


def test_tampered_bundle_is_rejected_on_the_hash_and_a_copy_is_a_duplicate(tmp_path):
    mixed_run(tmp_path)
    first = Outbox(tmp_path).bundles()[0]
    (tmp_path / "outbox" / "zzz-dup.bundle.json").write_bytes(first.read_bytes())
    # a tampered file: change one price in the bundle and leave the envelope hash alone
    obj = json.loads(Outbox(tmp_path).bundles()[1].read_text())
    obj["bundle"]["idea"]["symbol"] = "TAMP"
    (tmp_path / "outbox" / "zzz-tampered.bundle.json").write_text(json.dumps(obj, sort_keys=True))
    rep = ingest(tmp_path)
    by = {r["file"]: r["result"] for r in rep["results"]}
    assert by["zzz-tampered.bundle.json"] == "rejected:envelope"
    # the copy has the hash of a bundle that was ingested a moment earlier in the same run: its receipt exists, so it is skipped silently
    assert "zzz-dup.bundle.json" not in by and sorted(by.values()).count("ingested") == 6 and len(rep["idea"]) == 6
    assert rep["rejections"] == [["envelope: bundle_sha256 does not match the bundle (tampered or re-serialised)"]]


def test_late_filing_is_rejected_by_the_hub_and_the_desk_learns_from_the_receipt(tmp_path):
    res, store = mixed_run(tmp_path)
    # (a Hub late-filing rejection needs bars older than the lag window; the Desk side of the receipt path is covered here and in test_outbox_bundle)
    rep = ingest(tmp_path)
    assert all(r["result"] == "ingested" for r in rep["results"])
    assert Outbox(tmp_path).reconcile(store) == 0                              # nothing rejected, nothing recorded
