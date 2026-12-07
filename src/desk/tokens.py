"""`ds_` tokens, scope `submit` only (desk.md sections 2 and 4). Token name is `<user>.desk`. Opaque bearer `ds_<id>_<secret>`;
only the SHA-256 of the 256-bit secret is stored and it is compared in constant time. The secret is shown once, by `create`.
`--ttl` is required (D19), at most 90 days. Not built: rotate and audit (the CLI verbs exist in the design)."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from .errors import DeskError

PREFIX = "ds"
SCOPES = frozenset({"submit"})
MAX_TTL = timedelta(days=90)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,28}\.desk\Z")       # '<user>.desk'; user at most 29 chars (multiuser.md)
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


class TokenService:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    def create(self, name, ttl, admission=None) -> tuple[str, str]:
        """(id, token string). `admission` is called with the number of submit tokens after this one and may refuse (item 4)."""
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise AuthError("bad token name: '<user>.desk' with a lowercase user of at most 29 characters")
        ttl = parse_ttl(ttl)
        if self.store.name_taken(name):
            raise AuthError(f"a token named {name!r} exists (names are unique, revoked ones included)")
        if admission is not None:
            admission(self.store.count_submit_tokens() + 1)
        now = self.clock.now().astimezone(timezone.utc)
        tid, secret = secrets.token_hex(8), secrets.token_hex(32)
        self.store.insert_token({"id": tid, "name": name, "scopes": ["submit"], "secret_sha256": _sha(secret), "created_at": now,
                                 "expires_at": now + ttl, "revoked_at": None})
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
        if not hmac.compare_digest(digest, row["secret_sha256"]):
            raise AuthError("invalid token")
        now = self.clock.now().astimezone(timezone.utc)
        if row["revoked_at"] is not None:
            raise AuthError("token revoked")
        if now >= row["expires_at"]:
            raise AuthError("token expired")
        if scope not in row["scopes"]:
            raise AuthError(f"missing scope: {scope}")
        return row

    def revoke(self, selector: str) -> None:
        row = next((r for r in self.store.list_tokens() if selector in (r["id"], r["name"])), None)
        if row is None:
            raise AuthError("no such token")
        self.store.revoke_token(row["id"], self.clock.now())

    def list(self) -> list[dict]:
        return [{k: v for k, v in r.items() if k != "secret_sha256"} for r in self.store.list_tokens()]
