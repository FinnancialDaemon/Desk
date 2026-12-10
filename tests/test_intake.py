"""desk.md section 11 item 1 (intake) through the route handler and over a real loopback socket."""
import json
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from desk import settings as S
from desk import tokens as T
from desk.clock import FakeClock
from desk.intake import Intake
from memstore import MemStore

NOW = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path):
    store, clock = MemStore(), FakeClock(NOW)
    st = S.Settings(tmp_path)
    st.set("quota_per_user", 2); st.set("quota_window_hours", 24); st.set("submissions_enabled", True)
    svc = T.TokenService(store, clock)
    _, amy = svc.create("amy.desk", "7d")
    _, bob = svc.create("bob.desk", "7d")
    return Intake(store, svc, st, clock), store, amy, bob, st, svc


def call(it, method, path, token=None, body=b"", raw=None):
    h = {"authorization": f"Bearer {token}"} if token else {}
    if raw is None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    return it.handle(method, path, h, body)


def test_post_exact_body_returns_202_and_envelope(env):
    it, store, amy, *_ = env
    status, body = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})
    assert status == 202 and body["state"] == "queued" and uuid.UUID(body["submission_id"])
    assert {"as_of", "quality", "status"} <= set(body)
    assert store.subs[body["submission_id"]]["token_name"] == "amy.desk"


@pytest.mark.parametrize("body", [{"symbol": "AAPL", "x": 1}, {}, {"symbol": "aapl"}, {"symbol": "A" * 16}, {"symbol": 5}, {"symbol": "ES:FUT:202606"},
                                  {"symbol": "A B"}, [], "AAPL", {"symbol": None}])
def test_post_bad_bodies_are_422(env, body):
    it, store, amy, *_ = env
    status, out = call(it, "POST", "/v1/submissions", amy, body)
    assert status == 422 and out["code"] == "invalid_field" and not store.subs


def test_post_over_256_bytes_and_malformed_json_are_422(env):
    it, store, amy, *_ = env
    assert call(it, "POST", "/v1/submissions", amy, b'{"symbol":"AAPL"' + b" " * 300 + b"}")[0] == 422
    assert call(it, "POST", "/v1/submissions", amy, b"{nope")[0] == 422
    assert call(it, "POST", "/v1/submissions", amy, b"\xff\xfe")[0] == 422
    assert not store.subs


def test_auth_required_scope_and_expiry(env):
    it, store, amy, bob, st, svc = env
    assert call(it, "POST", "/v1/submissions", None, {"symbol": "AAPL"})[0] == 401
    assert call(it, "POST", "/v1/submissions", "ds_bad", {"symbol": "AAPL"})[0] == 401
    assert call(it, "GET", "/v1/submissions/" + str(uuid.uuid4()), None)[0] == 401
    it.clock.set(NOW + timedelta(days=8))
    assert call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[0] == 401
    assert not store.subs


def test_quota_enforced_and_over_quota_inserts_nothing(env):
    it, store, amy, bob, *_ = env
    assert call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[0] == 202
    assert call(it, "POST", "/v1/submissions", amy, {"symbol": "MSFT"})[0] == 202
    status, out = call(it, "POST", "/v1/submissions", amy, {"symbol": "NVDA"})
    assert status == 429 and out["code"] == "refused_quota" and len(store.subs) == 2
    assert call(it, "POST", "/v1/submissions", bob, {"symbol": "NVDA"})[0] == 202


def test_identical_open_submission_returns_existing_id_without_using_quota(env):
    it, store, amy, *_ = env
    a = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[1]["submission_id"]
    for _ in range(3):
        assert call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[1]["submission_id"] == a
    assert call(it, "POST", "/v1/submissions", amy, {"symbol": "MSFT"})[0] == 202


def test_unset_quota_or_disabled_is_503_not_configured_and_names_the_setting(env, tmp_path):
    it, store, amy, bob, st, svc = env
    del st.data["quota_per_user"]
    status, out = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})
    assert status == 503 and out["code"] == "not_configured" and "quota_per_user" in out["reason"] and not store.subs
    st.data["quota_per_user"] = 2
    del st.data["quota_window_hours"]
    assert "quota_window_hours" in call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[1]["reason"]
    st.data["quota_window_hours"] = 24
    st.data["submissions_enabled"] = False
    status, out = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})
    assert status == 503 and "submissions_enabled" in out["reason"]


def test_two_parallel_posts_at_the_limit_admit_exactly_one(tmp_path):
    store, clock = MemStore(), FakeClock(NOW)
    st = S.Settings(tmp_path)
    st.set("quota_per_user", 1); st.set("quota_window_hours", 24); st.set("submissions_enabled", True)
    svc = T.TokenService(store, clock)
    _, amy = svc.create("amy.desk", "7d")
    it = Intake(store, svc, st, clock)
    out, gate = [], threading.Barrier(2)

    def go(sym):
        gate.wait()
        out.append(call(it, "POST", "/v1/submissions", amy, {"symbol": sym})[0])

    ts = [threading.Thread(target=go, args=(s,)) for s in ("AAPL", "MSFT")]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(out) == [202, 429] and len(store.subs) == 1


def test_get_other_tokens_id_is_404_byte_identical_to_a_missing_id(env):
    it, store, amy, bob, *_ = env
    sid = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})[1]["submission_id"]
    store.set_submission(sid, "approved", {"feedback": ["ok"]}, "th-1")
    s_own, own = call(it, "GET", f"/v1/submissions/{sid}", amy)
    assert s_own == 200 and own["state"] == "approved" and own["result"] == {"feedback": ["ok"]} and "thesis_id" not in own
    s1, other = call(it, "GET", f"/v1/submissions/{sid}", bob)
    s2, missing = call(it, "GET", f"/v1/submissions/{uuid.uuid4()}", bob)
    s3, junk = call(it, "GET", "/v1/submissions/not-a-uuid", bob)
    assert s1 == s2 == s3 == 404
    assert json.dumps(other, sort_keys=True) == json.dumps(missing, sort_keys=True) == json.dumps(junk, sort_keys=True)
    assert other["code"] == "not_found"


def test_health_is_public_and_carries_no_budget_figures(env):
    it, *_ = env
    status, out = call(it, "GET", "/v1/health")
    assert status == 200 and out["status"] == "ok" and "profile_active" in out and "version" in out
    assert not {"cap", "budget", "cost", "quota"} & {k for k in out}


def test_unknown_route_and_method(env):
    it, _, amy, *_ = env
    assert call(it, "GET", "/v1/nope", amy)[0] == 404
    assert call(it, "DELETE", "/v1/submissions/x", amy)[0] == 405
    assert call(it, "POST", "/v1/health")[0] == 405


def test_errors_never_echo_the_symbol_or_token(env):
    it, _, amy, *_ = env
    status, out = call(it, "POST", "/v1/submissions", amy, {"symbol": "zzz-secret"})
    assert "zzz-secret" not in json.dumps(out) and amy not in json.dumps(out)


def test_real_http_loopback_roundtrip(env):
    from desk.server import make_server
    it, store, amy, *_ = env
    srv = make_server(it, "127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/submissions", data=b'{"symbol":"AAPL"}', method="POST",
                                     headers={"Authorization": f"Bearer {amy}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 202 and json.loads(r.read())["state"] == "queued"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/v1/submissions", data=b"x" * 5000, method="POST",
                                                          headers={"Authorization": f"Bearer {amy}"}))
        assert e.value.code == 422
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health") as r:
            assert json.loads(r.read())["status"] == "ok"
    finally:
        srv.shutdown(); srv.server_close()


def test_server_refuses_a_non_loopback_bind(env):
    from desk.server import make_server
    from desk.errors import ConfigError
    with pytest.raises(ConfigError):
        make_server(env[0], "0.0.0.0", 0)


def test_no_route_ever_returns_the_token_name_or_a_user_identifier(env):
    it, store, amy, bob, *_ = env
    seen = []
    sid = call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL"})
    seen.append(sid)
    store.set_submission(sid[1]["submission_id"], "approved", {"feedback": []}, "th-1")
    for r in (call(it, "GET", f"/v1/submissions/{sid[1]['submission_id']}", amy), call(it, "GET", "/v1/health"),
              call(it, "POST", "/v1/submissions", amy, {"symbol": "AAPL", "x": 1}), call(it, "GET", "/v1/submissions/x", bob)):
        seen.append(r)
    blob = json.dumps(seen)
    assert "amy" not in blob and "bob" not in blob and "th-1" not in blob and "token_name" not in blob
