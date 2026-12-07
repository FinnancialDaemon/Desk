"""Credential custody (desk.md section 10). A model credential is a mode-600 file in the run job's OS user's home: never in the
service user's `secrets/`, never in a log, never in the tool process's environment. `Credential` masks itself when printed."""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from .errors import ConfigError

SAFE_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR")      # the tool process gets nothing else (allow-list, not a block-list)


class Credential:
    __slots__ = ("_secret",)

    def __init__(self, secret: str):
        self._secret = secret

    def reveal(self) -> str:
        return self._secret

    def __repr__(self):
        return "Credential(***)"

    __str__ = __repr__


def load_credential(path: Path) -> Credential:
    """Refuses a missing file, a symlink, anything not owned by this user, and any mode but 600. Messages never hold the content."""
    p = Path(path)
    try:
        st = os.lstat(p)
    except OSError:
        raise ConfigError("the credential file does not exist") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ConfigError("the credential file must be a regular file, not a link")
    if st.st_uid != os.geteuid():
        raise ConfigError("the credential file is not owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o600:
        raise ConfigError("the credential file must be mode 600")
    secret = p.read_text().strip()
    if not secret or "\n" in secret:
        raise ConfigError("the credential file must hold one non-empty line")
    return Credential(secret)


def tool_env(environ: dict) -> dict:
    """The environment of the tool process: an allow-list. No credential, no DSN, no token variable can get through."""
    return {k: v for k, v in environ.items() if k in SAFE_ENV}


def scrub(text: str, *secrets: str) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+", r"\1=***", text)
