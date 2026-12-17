"""`ds_` tokens, scope `submit` only (desk.md sections 2 and 4). Token name is `<user>.desk`. Opaque bearer `ds_<id>_<secret>`;
only the SHA-256 of the 256-bit secret is stored and it is compared in constant time. The secret is shown once, by `create`.
`--ttl` is required (D19), at most 90 days. `rotate` gives a new secret for the same id (the old one lives on for `--grace`, at most 1 day); every operation and every failed
verification of a known id is audited (id, action, endpoint template, status; never a secret, a symbol or a submission id)."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from .errors import DeskError

PREFIX = "ds"
SCOPES = frozenset({"submit"})
MAX_TTL = timedelta(days=90)
MAX_GRACE = timedelta(days=1)
USER_PART = r"[a-z0-9][a-z0-9_-]{0,23}"                              # one user-name rule for create and audit: 1 to 24 chars (owner rule 2026-12-08)
USER_RE = re.compile(rf"^{USER_PART}\Z")
NAME_RE = re.compile(rf"^{USER_PART}\.desk\Z")                     # '<user>.desk'
ID_RE = re.compile(r"^[0-9a-f]{16}\Z")
SECRET_RE = re.compile(r"^[0-9a-f]{64}\Z")
TTL_RE = re.compile(r"^([0-9]+)([dhm])\Z")
_DUMMY = hashlib.sha256(b"desk-dummy").hexdigest()


class AuthError(DeskError):
    code = "auth"


def parse_ttl(text) -> timedelta:
    m = TTL_RE.match(str(text or "").strip())
    if not m:
        raise AuthError("--ttl is required: a number and d, h or m (for example 30d)")
    ttl = timedelta(**{{"d": "days", "h": "hours", "m": "minutes"}[m.group(2)]: int(m.group(1))})
    if ttl <= timedelta(0) or ttl > MAX_TTL:
        raise AuthError(f"ttl must be positive and at most {MAX_TTL.days} days")
    return ttl


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def parse_token(token):
    if not isinstance(token, str):
        return None
    parts = token.split("_", 2)
    if len(parts) != 3 or parts[0] != PREFIX or not ID_RE.match(parts[1]) or not SECRET_RE.match(parts[2]):
        return None
    return parts[1], parts[2]


@contextlib.contextmanager
def _delivery(deliver, token, rolled_back):
    """`deliver` (an object with write(secret) and discard()) gets the secret BEFORE the store changes. If the store change fails the file is
    removed only when `rolled_back()` confirms the store still holds the old state; when that cannot be confirmed the file is kept."""
    if deliver is None:
        yield
        return
    try:
        deliver.write(token)
    except BaseException:
        deliver.discard()
        raise
    try:
        yield
    except BaseException:
        try:
            confirmed = rolled_back()
        except Exception:
            confirmed = False
        if confirmed:
            deliver.discard()
        raise




def audit_user(svc, user, as_json) -> list[dict]:
    """`audit --user NAME --json`: that user's tokens (`NAME.<service>`), never a secret or hash."""
    if not as_json or user is None:
        raise AuthError("--user and --json go together")
    if not USER_RE.match(user):
        raise AuthError(f"bad user name: {USER_PART}")
    now = svc.clock.now().astimezone(timezone.utc)
    calls: dict = {}
    for at, tid, action, _e, _s in svc.store.audit_rows(False, None):
        if action == "call":
            n, last = calls.get(tid, (0, None))
            calls[tid] = (n + 1, at if last is None or at > last else last)
    out = []
    for r in svc.store.list_tokens():
        if r["name"].split(".", 1)[0] != user:
            continue
        status = "revoked" if r["revoked_at"] is not None else "expired" if now >= r["expires_at"] else "active"
        n, last = calls.get(r["id"], (0, None))
        out.append({"name": r["name"], "status": status, "expires_at": r["expires_at"], "calls": n, "last_used": last})
    return out


class TokenService:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    def create(self, name, ttl, admission=None, deliver=None) -> tuple[str, str]:
        """(id, token string). `admission` is called with the number of submit tokens after this one and may refuse (item 4)."""
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise AuthError("bad token name: '<user>.desk' with a lowercase user of at most 24 characters")
        ttl = parse_ttl(ttl)
        if self.store.name_taken(name):
            raise AuthError(f"a token named {name!r} exists (names are unique, revoked ones included)")
        if admission is not None:
            admission(self.store.count_submit_tokens() + 1)
        now = self.clock.now().astimezone(timezone.utc)
        tid, secret = secrets.token_hex(8), secrets.token_hex(32)
        with _delivery(deliver, f"{PREFIX}_{tid}_{secret}", lambda: self.store.get_token(tid) is None):
            self.store.insert_token_audited({"id": tid, "name": name, "scopes": ["submit"], "secret_sha256": _sha(secret), "created_at": now,
                                             "expires_at": now + ttl, "revoked_at": None, "prev_sha256": None, "prev_valid_until": None}, now)
        return tid, f"{PREFIX}_{tid}_{secret}"

    def verify(self, token, scope="submit") -> dict:
        """The token row, or AuthError with a public reason that never says which part was wrong beyond the class of failure."""
        parsed = parse_token(token)
        if parsed is None:
            raise AuthError("invalid token")
        tid, secret = parsed
        row = self.store.get_token(tid)
        digest = _sha(secret)
        if row is None:
            hmac.compare_digest(digest, _DUMMY)
            raise AuthError("invalid token")
        now = self.clock.now().astimezone(timezone.utc)
        ok = hmac.compare_digest(digest, row["secret_sha256"])
        prev = row.get("prev_sha256")
        if not ok and prev and row.get("prev_valid_until") and now < row["prev_valid_until"]:
            ok = hmac.compare_digest(digest, prev)           # the old secret during a rotation grace
        if not ok:
            self._fail(now, tid, "bad_secret", 401, "invalid token")
        if row["revoked_at"] is not None:
            self._fail(now, tid, "revoked", 401, "token revoked")
        if now >= row["expires_at"]:
            self._fail(now, tid, "expired", 401, "token expired")
        if scope not in row["scopes"]:
            self._fail(now, tid, "denied_scope", 403, f"missing scope: {scope}")
        return row

    def _fail(self, now, tid, action, status, message):
        self._safe_audit(now, tid, action, None, status)
        raise AuthError(message)

    def _safe_audit(self, now, tid, action, endpoint, status):
        try:
            self.store.add_audit(now, tid, action, endpoint, status)
        except Exception:        # an audit write must not turn a refusal or a call into a crash; the owner sees gaps with `tokens audit`
            pass

    def audit_call(self, token_id, endpoint: str, status: int) -> None:
        self._safe_audit(self.clock.now().astimezone(timezone.utc), token_id, "call", endpoint, status)

    def revoke(self, selector: str) -> None:
        row = next((r for r in self.store.list_tokens() if selector in (r["id"], r["name"])), None)
        if row is None:
            raise AuthError("no such token")
        self.store.revoke_token(row["id"], self.clock.now())
        self.store.add_audit(self.clock.now().astimezone(timezone.utc), row["id"], "revoke", None, None)

    def rotate(self, selector: str, grace=None, deliver=None) -> tuple[str, str]:
        """(id, new token string): a new secret, same id, scopes and lifetime (the expiry restarts from now). The old secret stays
        valid for `grace` (none by default, at most one day). A revoked token is not revived. The string is shown once."""
        row = next((r for r in self.store.list_tokens() if selector in (r["id"], r["name"])), None)
        if row is None:
            raise AuthError("no such token")
        if row["revoked_at"] is not None:
            raise AuthError("token is revoked")
        g = timedelta(0) if grace is None else parse_ttl(grace)
        if g > MAX_GRACE:
            raise AuthError("grace too long: the maximum is 1 day")
        now = self.clock.now().astimezone(timezone.utc)
        # Compute the token lifetime in UTC so a store returning local-tz
        # timestamps (e.g. America/New_York) cannot shift the delta across a
        # DST boundary when the two instants fall in different zones.
        created = row["created_at"].astimezone(timezone.utc)
        expires = row["expires_at"].astimezone(timezone.utc)
        lifetime = expires - created
        secret = secrets.token_hex(32)
        with _delivery(deliver, f"{PREFIX}_{row['id']}_{secret}", lambda: self.store.get_token(row["id"])["secret_sha256"] == row["secret_sha256"]):
            self.store.rotate_token_audited(row["id"], _sha(secret), row["secret_sha256"] if g > timedelta(0) else None,
                                            now + g if g > timedelta(0) else None, now + lifetime, now)
        return row["id"], f"{PREFIX}_{row['id']}_{secret}"

    def audit(self, failed_only: bool = False, limit: int | None = None) -> list:
        """Rows (at, token_id, action, endpoint, status), oldest first; `failed_only`: refusals and statuses of 400 or more."""
        if limit is not None and limit < 1:
            raise AuthError("--limit must be 1 or more")
        return self.store.audit_rows(failed_only, limit)

    def list(self) -> list[dict]:
        return [{k: v for k, v in r.items() if k != "secret_sha256"} for r in self.store.list_tokens()]
