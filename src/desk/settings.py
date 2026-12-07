"""The owner's numbers (budget pools, quotas, caps, revision rounds, vendors): <home>/settings.json, mode 600, no defaults.
Unset means the code refuses and names the setting (`missing_setting:<name>`). Set only at the local CLI (`desk settings set`)."""
from __future__ import annotations

import json
import os
import re
import shlex
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from .canon import DEC_RE
from .errors import ConfigError, Refused

INTS = {"quota_per_user": 1, "quota_window_hours": 1, "max_candidates_system": 0, "max_candidates_submission": 0,
        "revision_rounds_max": 0, "retention_days": 1}
DECS = {"per_call_max_cost", "per_run_cap"}
STRS = {"analyst_vendor", "counsel_vendor"}
BOOLS = {"submissions_enabled"}
HOST_NAMES = ("api", "claude", "agy", "opencode", "hermes")
HOST_ROLES = ("analyst", "counsel")
FEEDER_NAMES = ("DataFeeder", "NewsFeeder", "Screener", "Registrar-Hub")
HOST_FIELDS = ("endpoint", "command", "workdir", "time_limit_seconds", "credential_file", "credential_env", "model")
HOST_RE = re.compile(r"^host\.(analyst|counsel)\.(endpoint|command|workdir|time_limit_seconds|credential_file|credential_env|model)\Z")
FEEDER_RE = re.compile(r"^feeder_url\.(DataFeeder|NewsFeeder|Screener|Registrar-Hub)\Z")
PRICE_RE = re.compile(r"^price_(in|out)_per_mtok\.([a-z0-9][a-z0-9_-]{0,39})\Z")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}\Z")
CAP_RE = re.compile(r"^cap\.(system|submission)\.([a-z0-9][a-z0-9_-]{0,39})\Z")
VENDOR_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}\Z")
POOLS = ("system", "submission")
RUN_REQUIRED = ["quota_per_user", "quota_window_hours", "analyst_vendor", "counsel_vendor", "max_candidates_system",
                "max_candidates_submission", "revision_rounds_max", "per_call_max_cost", "per_run_cap"]


def is_int_name(name: str) -> bool:
    return name in INTS or (HOST_RE.match(name) is not None and name.endswith(".time_limit_seconds"))


def _url_ok(v) -> bool:
    if not isinstance(v, str) or any(c.isspace() for c in v):
        return False
    u = urlsplit(v)
    return u.scheme in ("http", "https") and bool(u.hostname) and not u.username and not u.password


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class Settings:
    def __init__(self, home: Path):
        self.path = Path(home) / "settings.json"
        self.data: dict = json.loads(self.path.read_text()) if self.path.exists() else {}

    def set(self, name: str, value) -> None:
        if name in INTS:
            if not _is_int(value) or value < INTS[name]:
                raise ConfigError(f"{name} must be an integer >= {INTS[name]}")
            if name == "revision_rounds_max" and value > 2:
                raise ConfigError("revision_rounds_max is at most 2 (design S12)")
        elif name in ("analyst_host", "counsel_host"):
            if value not in HOST_NAMES:
                raise ConfigError(f"{name} must be one of {', '.join(HOST_NAMES)}")
        elif FEEDER_RE.match(name):
            if not _url_ok(value):
                raise ConfigError(f"{name} must be an http(s) URL without credentials")
        elif HOST_RE.match(name):
            self._check_host_field(name, value)
        elif name in DECS or CAP_RE.match(name) or PRICE_RE.match(name):
            if not isinstance(value, str) or not DEC_RE.fullmatch(value) or Decimal(value) < 0:
                raise ConfigError(f"{name} must be a non-negative decimal string")
        elif name in STRS:
            if not isinstance(value, str) or not VENDOR_RE.match(value):
                raise ConfigError(f"{name} must be a vendor id (lowercase letters, digits, - or _)")
        elif name in BOOLS:
            if not isinstance(value, bool):
                raise ConfigError(f"{name} must be true or false")
        else:
            raise ConfigError(f"unknown setting {name!r}")
        self.data[name] = value
        self._save()

    @staticmethod
    def _check_host_field(name, value):
        field = name.rsplit(".", 1)[1]
        if field == "time_limit_seconds":
            if not _is_int(value) or value < 1:
                raise ConfigError(f"{name} must be an integer >= 1")
        elif field == "endpoint":
            if not _url_ok(value):
                raise ConfigError(f"{name} must be an http(s) URL without credentials")
        elif field == "command":
            try:
                ok = isinstance(value, str) and bool(shlex.split(value))
            except ValueError:
                ok = False
            if not ok:
                raise ConfigError(f"{name} must be a command line (executable first)")
        elif field in ("workdir", "credential_file"):
            if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
                raise ConfigError(f"{name} must be an absolute path")
        elif field == "credential_env":
            if not isinstance(value, str) or not ENV_RE.match(value):
                raise ConfigError(f"{name} must be an environment variable name")
        elif not isinstance(value, str) or not MODEL_RE.match(value):
            raise ConfigError(f"{name} must be a model id")

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, sort_keys=True, indent=1)
        os.replace(tmp, self.path)

    def get(self, name):
        return self.data.get(name)

    def int(self, name) -> int:
        v = self.data.get(name)
        if v is None:
            raise Refused(f"missing_setting:{name}", f"setting {name} is unset (the owner's number; no default)")
        return v

    def dec(self, name) -> Decimal:
        v = self.data.get(name)
        if v is None:
            raise Refused(f"missing_setting:{name}", f"setting {name} is unset (the owner's number; no default)")
        try:
            return Decimal(v)
        except InvalidOperation:
            raise ConfigError(f"{name} is not a decimal") from None

    def price(self, direction: str, vendor: str) -> Decimal | None:
        """The owner's price in cost units per million tokens (direction 'in' or 'out'); None when unset (unmetered)."""
        v = self.data.get(f"price_{direction}_per_mtok.{vendor}")
        return Decimal(v) if v is not None else None

    def vendors(self) -> tuple[str, str]:
        for n in ("analyst_vendor", "counsel_vendor"):
            if self.data.get(n) is None:
                raise Refused(f"missing_setting:{n}", f"setting {n} is unset")
        return self.data["analyst_vendor"], self.data["counsel_vendor"]

    def cap(self, pool: str, provider: str) -> Decimal:
        return self.dec(f"cap.{pool}.{provider}")

    def required_for_run(self) -> list[str]:
        names = list(RUN_REQUIRED)
        a, b = self.data.get("analyst_vendor"), self.data.get("counsel_vendor")
        for pool in POOLS:
            names += [f"cap.{pool}.{v}" for v in sorted({x for x in (a, b) if x})]
        return names

    def missing_for_run(self) -> list[str]:
        return [n for n in self.required_for_run() if self.data.get(n) is None]

    def require_run(self) -> None:
        miss = self.missing_for_run()
        if miss:
            raise Refused(f"missing_setting:{miss[0]}", f"unset: {', '.join(miss)} (the owner's numbers; no defaults)")
