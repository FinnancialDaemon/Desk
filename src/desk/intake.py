"""Intake routes (desk.md section 4). The route logic is a pure method over a store, so it is tested without a socket.
No model, no credential, no outbound call lives here. No symbol is ever logged; errors never echo input."""
from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta

from .tokens import AuthError

VERSION = "0.1.0"
SYMBOL_RE = re.compile(r"^[A-Z0-9.\-^=]{1,15}\Z")
MAX_BODY = 256


class Intake:
    def __init__(self, store, tokens, settings, clock, profile_active=lambda: False):
        self.store, self.tokens, self.settings, self.clock, self.profile_active = store, tokens, settings, clock, profile_active

    def _env(self, code, body, quality="ok"):
        return {**body, "as_of": self.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "quality": quality, "status": "error" if "code" in body else "ok"}

    def _err(self, status, code, reason):
        return status, self._env(code, {"code": code, "reason": reason}, "n/a")

    def _auth(self, headers):
        h = headers.get("authorization", "")
        if not h.lower().startswith("bearer "):
            raise AuthError("missing token")
        return self.tokens.verify(h[7:].strip(), "submit")

    def handle(self, method: str, path: str, headers: dict, body: bytes):
        headers = {k.lower(): v for k, v in headers.items()}
        path = path.split("?", 1)[0]
        if path == "/v1/health":
            if method != "GET":
                return self._err(405, "method_not_allowed", "GET only")
            return 200, self._env("ok", {"status": "ok", "version": VERSION, "profile_active": bool(self.profile_active())})
        if path == "/v1/submissions":
            if method != "POST":
                return self._err(405, "method_not_allowed", "POST only")
            return self._post(headers, body)
        m = re.fullmatch(r"/v1/submissions/([^/]{1,64})", path)
        if m:
            if method != "GET":
                return self._err(405, "method_not_allowed", "GET only")
            return self._get(headers, m.group(1))
        return self._err(404, "not_found", "no such route")

    def _audited(self, tok, template, result):
        self.tokens.audit_call(tok["id"], template, result[0])        # endpoint template only: no symbol, no submission id
        return result

    def _post(self, headers, body: bytes):
        try:
            tok = self._auth(headers)
        except AuthError as e:
            return self._err(401, "unauthorized", e.reason)
        return self._audited(tok, "POST /v1/submissions", self._post_checked(tok, body))

    def _post_checked(self, tok, body: bytes):
        if len(body) > MAX_BODY:
            return self._err(422, "invalid_field", f"the body is at most {MAX_BODY} bytes")
        try:
            obj = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self._err(422, "invalid_field", "the body must be JSON")
        if not isinstance(obj, dict) or set(obj) != {"symbol"}:
            return self._err(422, "invalid_field", 'the body must be exactly {"symbol": "<TICKER>"}')
        sym = obj["symbol"]
        if not isinstance(sym, str) or not SYMBOL_RE.fullmatch(sym) or ":" in sym:
            return self._err(422, "invalid_field", "symbol is malformed or not a covered stock or ETF symbol")
        for name in ("quota_per_user", "quota_window_hours"):
            if self.settings.get(name) is None:
                return self._err(503, "not_configured", f"setting {name} is unset (the owner's number)")
        if self.settings.get("submissions_enabled") is not True:
            return self._err(503, "not_configured", "submissions_enabled is not set (the owner enables submissions after the admission check)")
        now = self.clock.now()
        window = now - timedelta(hours=self.settings.get("quota_window_hours"))
        result, sid = self.store.admit_submission(tok["name"], sym, now, self.settings.get("quota_per_user"), window)
        if result == "over_quota":
            return self._err(429, "refused_quota", "the per-user quota for this window is used")
        return 202, self._env("ok", {"submission_id": sid, "state": "queued"})

    def _get(self, headers, sid):
        try:
            tok = self._auth(headers)
        except AuthError as e:
            return self._err(401, "unauthorized", e.reason)
        row = self.store.get_submission(sid, tok["name"])
        if row is None:
            return self._audited(tok, "GET /v1/submissions/{id}", self._err(404, "not_found", "no such submission"))
        return self._audited(tok, "GET /v1/submissions/{id}",
                             (200, self._env("ok", {"submission_id": row["submission_id"], "state": row["state"], "result": row["result"]})))
