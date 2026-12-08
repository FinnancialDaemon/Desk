"""tokens rotate and audit (desk.md section 2.1): a new secret for the same id, a bounded grace for the old one, an audit trail with
token ids, endpoint templates and statuses and never a secret; the same contract on both stores."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from desk import cli, intake as I, settings as S, tokens as T
from desk.clock import FakeClock
from memstore import MemStore
from desk.store import PgStore

T0 = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(params=["mem", "pg"])
def store(request):
    if request.param == "mem":
        return MemStore()
    dsn, schema, _ = request.getfixturevalue("pgschema")
    return PgStore(dsn, schema)


def mk(store):
    clock = FakeClock(T0)
    return T.TokenService(store, clock), clock


def test_rotate_gives_new_secret_same_id_and_old_dies_at_once(store):
    svc, clock = mk(store)
    tid, old = svc.create("amy.desk", "7d")
    tid2, new = svc.rotate("amy.desk")
    assert tid2 == tid and new != old and new.startswith(f"ds_{tid}_")
    assert svc.verify(new)["id"] == tid
    with pytest.raises(T.AuthError):
        svc.verify(old)


def test_rotate_grace_keeps_old_secret_until_it_ends(store):
    svc, clock = mk(store)
    _, old = svc.create("amy.desk", "7d")
    _, new = svc.rotate("amy.desk", "1h")
    assert svc.verify(old) and svc.verify(new)
    clock.set(T0 + timedelta(hours=1, minutes=1))
    with pytest.raises(T.AuthError):
        svc.verify(old)
    assert svc.verify(new)


def test_rotate_refusals(store):
    svc, _ = mk(store)
    svc.create("amy.desk", "7d")
    with pytest.raises(T.AuthError):
        svc.rotate("amy.desk", "2d")            # grace over one day
    with pytest.raises(T.AuthError):
        svc.rotate("amy.desk", "soon")
    with pytest.raises(T.AuthError):
        svc.rotate("nope.desk")
    svc.revoke("amy.desk")
    with pytest.raises(T.AuthError):
        svc.rotate("amy.desk")                  # a revoked token is not revived


def test_rotate_restarts_expiry_with_the_same_lifetime(store):
    svc, clock = mk(store)
    tid, _ = svc.create("amy.desk", "7d")
    clock.set(T0 + timedelta(days=5))
    svc.rotate("amy.desk")
    assert store.get_token(tid)["expires_at"] == T0 + timedelta(days=12)


def test_audit_records_operations_and_failures_without_secrets(store):
    svc, clock = mk(store)
    _, tok = svc.create("amy.desk", "7d")
    svc.rotate("amy.desk")
    with pytest.raises(T.AuthError):
        svc.verify(tok)                         # old secret: a failure for a known id
    with pytest.raises(T.AuthError):
        svc.verify("ds_" + "0" * 16 + "_" + "0" * 64)    # unknown id leaves no id behind
    svc.revoke("amy.desk")
    rows = svc.audit()
    actions = [r[2] for r in rows]
    assert actions[:2] == ["create", "rotate"] and "revoke" == actions[-1] and "bad_secret" in actions
    assert all(tok.split("_")[2] not in " ".join(map(str, r)) for r in rows)
    failed = svc.audit(failed_only=True)
    assert [r[2] for r in failed] == ["bad_secret"]
    assert len(svc.audit(limit=2)) == 2
    with pytest.raises(T.AuthError):
        svc.audit(limit=0)


def test_cli_rotate_and_audit(tmp_path, capsys):
    store, clock = MemStore(), FakeClock(T0)
    svc = T.TokenService(store, clock)
    _, old = svc.create("amy.desk", "7d")
    deps = {"store": store, "clock": clock}
    assert cli.main(["--home", str(tmp_path), "tokens", "rotate", "amy.desk", "--grace", "1h"], deps) == 0
    new = capsys.readouterr().out.strip().splitlines()[0]
    assert new.startswith("ds_") and new != old
    assert cli.main(["--home", str(tmp_path), "tokens", "rotate", "amy.desk", "--grace", "2d"], deps) == 2
    assert cli.main(["--home", str(tmp_path), "tokens", "rotate", "nope.desk"], deps) == 2
    capsys.readouterr()
    assert cli.main(["--home", str(tmp_path), "tokens", "audit"], deps) == 0
    out = capsys.readouterr().out
    rows = json.loads(out)
    assert [r["action"] for r in rows] == ["create", "rotate"]
    assert old.split("_")[2] not in out and new.split("_")[2] not in out
    assert cli.main(["--home", str(tmp_path), "tokens", "audit", "--failed", "--limit", "5"], deps) == 0
    assert cli.main(["--home", str(tmp_path), "tokens", "audit", "--limit", "0"], deps) == 2


def test_intake_audits_calls_by_template_never_by_symbol_or_submission_id():
    store, clock = MemStore(), FakeClock(T0)
    import tempfile, pathlib
    st = S.Settings(pathlib.Path(tempfile.mkdtemp()))
    st.set("quota_per_user", 2); st.set("quota_window_hours", 24); st.set("submissions_enabled", True)
    svc = T.TokenService(store, clock)
    tid, tok = svc.create("amy.desk", "7d")
    it = I.Intake(store, svc, st, clock)
    h = {"authorization": f"Bearer {tok}"}
    s, b = it.handle("POST", "/v1/submissions", h, b'{"symbol":"AAPL"}')
    it.handle("GET", f"/v1/submissions/{b['submission_id']}", h, b"")
    it.handle("GET", "/v1/submissions/abc", {"authorization": "Bearer ds_bad"}, b"")
    rows = svc.audit()
    calls = [r for r in rows if r[2] == "call"]
    assert [(r[3], r[4]) for r in calls] == [("POST /v1/submissions", 202), ("GET /v1/submissions/{id}", 200)]
    dump = json.dumps([[str(x) for x in r] for r in rows])
    assert "AAPL" not in dump and b["submission_id"] not in dump and "amy.desk" not in dump


def test_cli_audit_user_json(tmp_path, capsys):
    store, clock = MemStore(), FakeClock(T0)
    svc = T.TokenService(store, clock)
    _, tok = svc.create("amy.desk", "7d")
    svc.create("bob.desk", "7d")
    tid = tok.split("_")[1]
    svc.audit_call(tid, "POST /v1/submissions", 201)
    clock.advance(timedelta(hours=1)) if hasattr(clock, "advance") else None
    svc.audit_call(tid, "GET /v1/submissions/{id}", 200)
    deps = {"store": store, "clock": clock}
    assert cli.main(["--home", str(tmp_path), "tokens", "audit", "--user", "amy", "--json"], deps) == 0
    out = capsys.readouterr().out
    rows = json.loads(out)
    assert len(rows) == 1 and set(rows[0]) == {"name", "status", "expires_at", "calls", "last_used"}
    assert rows[0]["name"] == "amy.desk" and rows[0]["status"] == "active" and rows[0]["calls"] == 2 and rows[0]["last_used"]
    assert tok.split("_")[2] not in out and "sha256" not in out
    svc.revoke("amy.desk")
    cli.main(["--home", str(tmp_path), "tokens", "audit", "--user", "amy", "--json"], deps)
    assert json.loads(capsys.readouterr().out)[0]["status"] == "revoked"
    cli.main(["--home", str(tmp_path), "tokens", "audit", "--user", "zed", "--json"], deps)
    assert json.loads(capsys.readouterr().out) == []
    for argv in (["--user", "amy"], ["--json"], ["--user", "Amy", "--json"], ["--user", "1a", "--json"], ["--user", "a" * 25, "--json"]):
        assert cli.main(["--home", str(tmp_path), "tokens", "audit", *argv], deps) == 2
    capsys.readouterr()
    assert cli.main(["--home", str(tmp_path), "tokens", "audit"], deps) == 0     # unchanged
