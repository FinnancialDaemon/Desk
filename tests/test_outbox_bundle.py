"""desk.md section 11 item 9 (Desk side): write-once, deterministic hash, re-offer without receipt. The Hub side runs in test_hub_e2e."""
import json
import os
import stat
import uuid

import pytest

from desk import bundle as B
from desk.canon import sha256_obj
from desk.errors import DeskError
from desk.outbox import Outbox
from desk import validator as V
from fixtures import draft, profile, snapshot
from memstore import MemStore

SNAP = snapshot()
RID = str(uuid.uuid4())


def make(verdict="approve"):
    d = draft()
    rep = V.validate(d, SNAP, profile())
    idea = {"idea_id": "scr-1", "origin": "system", "symbol": "XYZ", "benchmark": "SPY", "plan_date": "2026-03-02",
            "bars_as_of": rep["bars_as_of"], "visibility": "public"}
    return B.build(idea, [{"n": 1, "body": d, "validator": rep}], [{"draft_n": 1, "round": 1, "verdict": verdict, "concerns": [{"severity": "low", "text": "ok"}]}],
                   {"draft_n": 1, "approved": verdict == "approve", "snapshot": {"reference_price": "100", "bars_as_of": rep["bars_as_of"]}})


def test_bundle_shape_count_and_hash_over_the_bundle_member():
    b = make()
    assert set(b) == {"schema", "idea", "drafts", "verdicts", "thesis"} and b["schema"] == "desk-bundle/1"
    data, sha = B.file_bytes(b, "desk")
    obj = json.loads(data)
    assert obj["envelope"] == {"instance_id": "desk", "count": 4, "bundle_sha256": sha} and sha == sha256_obj(obj["bundle"])
    assert b["thesis"]["plan"] == b["drafts"][0]["body"]["plan"] and b["thesis"]["derived"] == b["drafts"][0]["validator"]["derived"]
    assert B.file_bytes(b, "desk") == (data, sha)


def test_unfileable_drafts_become_placeholders_without_model_text():
    rep = V.validate({"decision": "PROPOSE", "reasons": ["secret model words"], "bogus": 1}, SNAP, profile())
    assert not B.fileable(rep)
    body = B.filed_body({"decision": "PROPOSE", "reasons": ["secret model words"]}, rep)
    assert body["decision"] == "DISCARD" and "secret model words" not in json.dumps(body) and "V1" in body["reasons"][0]
    ok = V.validate(draft(), SNAP, profile())
    assert B.fileable(ok) and B.filed_body(draft(), ok) == draft()
    low_rr = V.validate(draft(target_price="104"), SNAP, profile())          # V7 fails but structure is fine: filed as written
    assert B.fileable(low_rr) and not low_rr["valid"]
    crossed = V.validate(draft(stop_price="100"), SNAP, profile())            # V2 fails: cannot be filed as written
    assert not B.fileable(crossed)


def test_outbox_is_write_once_mode_440_and_never_rewrites(tmp_path):
    ob = Outbox(tmp_path)
    b = make()
    p, sha = ob.write(RID, 1, b, "desk")
    assert p.name == f"{RID}-1.bundle.json" and stat.S_IMODE(os.stat(p).st_mode) == 0o440
    before = p.read_bytes()
    with pytest.raises(DeskError):
        ob.write(RID, 1, make("reject"), "desk")
    assert p.read_bytes() == before and not [x for x in os.listdir(ob.dir) if x.startswith(".tmp")]


def test_no_receipt_means_pending_and_is_re_offered_in_place(tmp_path):
    ob = Outbox(tmp_path)
    p, sha = ob.write(RID, 1, make(), "desk")
    assert ob.pending() == [p] and ob.status(p) == "pending"
    ob.receipts.mkdir()
    (ob.receipts / f"{sha}.receipt").write_text("ingested\n")
    assert ob.pending() == [] and ob.status(p) == "ingested"
    assert p.exists()                                                       # never deleted by the Desk


def test_rejected_receipt_is_recorded_once_in_processed_by_hash(tmp_path):
    store = MemStore(); ob = Outbox(tmp_path)
    store.insert_run(RID, "real", __import__("datetime").datetime.now(__import__("datetime").timezone.utc), "ph")
    p, sha = ob.write(RID, 1, make(), "desk")
    ob.receipts.mkdir()
    (ob.receipts / f"{sha}.receipt").write_text("rejected:late_filing\n")
    assert ob.reconcile(store) == 1 and ob.reconcile(store) == 1
    assert store.proc[(f"bundle:{sha}", "ph")][1] == "rejected:late_filing"


def test_stray_files_in_the_outbox_are_ignored(tmp_path):
    ob = Outbox(tmp_path)
    ob.dir.mkdir()
    (ob.dir / "notes.txt").write_text("x")
    (ob.dir / "x.bundle.json").write_text("{}")
    assert ob.bundles() == []


def test_receipt_in_the_hubs_json_form_is_read(tmp_path):
    ob = Outbox(tmp_path)
    p, sha = ob.write(RID, 1, make(), "desk")
    ob.receipts.mkdir()
    (ob.receipts / f"{sha}.receipt").write_text(json.dumps({"bundle_sha256": sha, "result": "rejected:late_filing", "at": "x", "file": p.name}) + "\n")
    assert ob.status(p) == "rejected:late_filing"
    (ob.receipts / f"{sha}.receipt").write_text("{broken")
    assert ob.status(p) == "pending"
