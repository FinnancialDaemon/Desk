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


ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def load_env_credential(path: Path, var: str) -> Credential:
    """The credential as the named KEY=VALUE line of a secrets file (e.g.
    LLM_API_KEY in ~/.hermes/.env): same hardening as load_credential
    (regular file, no link, owned by this user, mode 600); the value is
    read at runtime and never printed."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", var or ""):
        raise ConfigError("the credential variable name is not a valid name")
    p = Path(path)
    try:
        st = os.lstat(p)
    except OSError:
        raise ConfigError("the credential file does not exist") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ConfigError("the credential file must be a regular file")
    if st.st_uid != os.geteuid():
        raise ConfigError("the credential file is not owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o600:
        raise ConfigError("the credential file must be mode 600")
    for line in p.read_text().splitlines():
        m = ENV_LINE.match(line.strip())
        if m and m.group(1) == var:
            value = m.group(2).strip()
            if (len(value) >= 2 and value[0] == value[-1]
                    and value[0] in ("'", '"')):
                value = value[1:-1]
            if not value:
                raise ConfigError(f"the credential file holds an empty {var}")
            return Credential(value)
    raise ConfigError(f"the credential file holds no {var} line")


def tool_env(environ: dict) -> dict:
    """The environment of the tool process: an allow-list. No credential, no DSN, no token variable can get through."""
    return {k: v for k, v in environ.items() if k in SAFE_ENV}


def scrub(text: str, *secrets: str) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+", r"\1=***", text)


class SecretFile:
    """Delivers one new secret to a path: mode 600 (set on the open descriptor), created exclusively (never overwrites), never follows a
    symlink at the last part, and the parent directory path must contain no symlink component (checked with realpath). `discard()`
    removes what `write` made. Nothing here ever returns or prints the secret."""

    def __init__(self, path):
        if not isinstance(path, (str, os.PathLike)) or not str(path).strip() or "\0" in str(path):
            raise ConfigError("--file needs a path")
        self.path = os.path.abspath(os.fspath(path))
        self._made = False
        if ".." in str(path).split("/"):
            raise ConfigError("the --file path must not contain ..")
        parent = os.path.dirname(self.path)
        if not os.path.isdir(parent):
            raise ConfigError("the --file directory does not exist")
        if os.path.realpath(parent) != parent:
            raise ConfigError("the --file directory path must not contain a symlink")
        if os.path.lexists(self.path):
            raise ConfigError("the --file path exists (a secret file is never overwritten or followed through a link)")

    def write(self, secret: str) -> None:
        """Temp file in the same directory (mode 600, exclusive), fsync, then an exclusive hard-link to the final name (atomic; never
        overwrites) and the temp is removed. On any failure the temp is deleted and the final path is not left behind."""
        parent = os.path.dirname(self.path)
        tmp = os.path.join(parent, f".{os.path.basename(self.path)}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError:
            raise ConfigError("the --file path cannot be created") from None
        try:
            try:
                with os.fdopen(fd, "w") as f:
                    os.fchmod(f.fileno(), 0o600)
                    f.write(secret + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            except OSError:
                raise ConfigError("the --file path cannot be written") from None
            try:
                os.link(tmp, self.path)
            except OSError:
                raise ConfigError("the --file path cannot be created") from None
            self._made = True
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                if self._made:
                    # the final name exists and so does a second copy of the secret: undo and report
                    self.discard()
                    raise ConfigError(f"the temporary secret file {tmp} could not be removed; the --file was removed too, retry") from None

    def discard(self) -> None:
        if self._made:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            self._made = False
