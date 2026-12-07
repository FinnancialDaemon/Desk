"""Background control of the intake daemon (`desk start|stop|status`), the pattern of the Screener and EventHub: a pidfile under
`<home>/run/`, a log under `<home>/logs/`, SIGTERM to stop, `GET /v1/health` on loopback to confirm. The daemon itself is
`desk serve` (foreground); the run job is never started here (it is started by the Scheduler, never by a request)."""
from __future__ import annotations

import http.client
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from .errors import ConfigError

START_WAIT_S = 10
STOP_WAIT_S = 15
INSTANCE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")


def _name(instance: str) -> str:
    if not isinstance(instance, str) or not INSTANCE_RE.fullmatch(instance):
        raise ConfigError("the instance name is a lowercase word of at most 32 characters")
    return instance


def pidfile(home: Path, instance: str) -> Path:
    return Path(home) / "run" / f"{_name(instance)}.pid"


def logfile(home: Path, instance: str) -> Path:
    return Path(home) / "logs" / f"{_name(instance)}.log"


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pid(home: Path, instance: str):
    """The pid in the pidfile when that process is alive, else None (a stale file is removed)."""
    f = pidfile(home, instance)
    try:
        pid = int(f.read_text().strip())
    except (OSError, ValueError):
        return None
    if pid > 0 and pid_alive(pid):
        return pid
    f.unlink(missing_ok=True)
    return None


def refuse_if_running(home: Path, instance: str, out) -> bool:
    pid = read_pid(home, instance)
    if pid is not None and pid != os.getpid():
        out(f"desk already runs for instance {instance} (pid {pid})")
        return True
    return False


def write_pid(home: Path, instance: str) -> None:
    f = pidfile(home, instance)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(str(os.getpid()))


def health(port: int) -> bool:
    """GET /v1/health on 127.0.0.1: the daemon answers 200."""
    try:
        c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=2)
        try:
            c.request("GET", "/v1/health")
            return c.getresponse().status == 200
        finally:
            c.close()
    except (OSError, http.client.HTTPException, ValueError):
        return False


def start(home: Path, instance: str, port: int, out) -> int:
    if refuse_if_running(home, instance, out):
        return 1
    log = logfile(home, instance)
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "desk", "--home", str(home), "--instance", instance, "--port", str(port), "serve"]
    with open(log, "ab") as lf:
        proc = subprocess.Popen(argv, stdout=lf, stderr=lf, stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + START_WAIT_S
    while time.time() < deadline:
        if proc.poll() is not None:
            out(f"error: desk exited at start (code {proc.returncode}); see {log}")
            return 1
        if health(port):
            out(f"desk up on 127.0.0.1:{port} (pid {proc.pid})")
            return 0
        time.sleep(0.1)
    out(f"error: desk did not answer on port {port} within {START_WAIT_S}s; see {log}")
    return 1


def stop(home: Path, instance: str, out) -> int:
    pid = read_pid(home, instance)
    if pid is None:
        out("desk is not running")
        return 0
    os.kill(pid, signal.SIGTERM)
    deadline = time.time() + STOP_WAIT_S
    while time.time() < deadline:
        try:
            os.waitpid(pid, os.WNOHANG)          # reap it when it is our own child (a zombie still answers kill 0)
        except ChildProcessError:
            pass
        if not pid_alive(pid):
            pidfile(home, instance).unlink(missing_ok=True)
            out("desk stopped")
            return 0
        time.sleep(0.1)
    out(f"error: pid {pid} did not stop within {STOP_WAIT_S}s")
    return 1


def status(home: Path, instance: str, port: int, out) -> int:
    pid = read_pid(home, instance)
    if pid is None:
        out("daemon: not running (desk start)")
    else:
        out(f"daemon: running (pid {pid}, port {port}, health {'ok' if health(port) else 'NOT ANSWERING'})")
    return 0
