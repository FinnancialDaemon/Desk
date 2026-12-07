"""Home and database connection strings. Home: --home, else $DESK_HOME, else $FINDAEMON_HOME/desk, else ~/.desk.
A DSN per role (owner, intake, run) comes from $DESK_PG_DSN_<ROLE> or <home>/secrets/pg_<role>.dsn (mode 600); never printed."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .errors import ConfigError

ROLES = ("owner", "intake", "run")


def home(arg: str | None = None) -> Path:
    if arg:
        return Path(arg).expanduser()
    if os.environ.get("DESK_HOME"):
        return Path(os.environ["DESK_HOME"]).expanduser()
    if os.environ.get("FINDAEMON_HOME"):
        return Path(os.environ["FINDAEMON_HOME"]).expanduser() / "desk"
    return Path.home() / ".desk"


def dsn(h: Path, role: str) -> str:
    if role not in ROLES:
        raise ConfigError("unknown database role")
    env = os.environ.get(f"DESK_PG_DSN_{role.upper()}")
    if env:
        return env.strip()
    f = Path(h) / "secrets" / f"pg_{role}.dsn"
    if not f.exists():
        raise ConfigError(f"no connection string for role {role}: set DESK_PG_DSN_{role.upper()} or create {f} (mode 600)")
    if stat.S_IMODE(f.stat().st_mode) != 0o600:
        raise ConfigError("the connection string file must be mode 600")
    text = f.read_text().strip()
    if not text or "\n" in text:
        raise ConfigError("the connection string file must hold one line")
    return text
