"""desk start|stop|status: pidfile, stale files, a real background intake daemon against PostgreSQL (loopback only)."""
import json
import os
import socket
import sys
import urllib.parse

import pytest

from desk import cli, daemon
from desk.errors import ConfigError


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_pidfile_handling(tmp_path):
    assert daemon.read_pid(tmp_path, "desk") is None
    daemon.pidfile(tmp_path, "desk").parent.mkdir(parents=True)
    daemon.pidfile(tmp_path, "desk").write_text("999999999")
    assert daemon.read_pid(tmp_path, "desk") is None and not daemon.pidfile(tmp_path, "desk").exists()   # stale file removed
    daemon.pidfile(tmp_path, "desk").write_text(str(os.getpid()))
    assert daemon.read_pid(tmp_path, "desk") == os.getpid()
    out = []
    daemon.pidfile(tmp_path, "desk").write_text(str(os.getppid()))
    assert daemon.refuse_if_running(tmp_path, "desk", out.append) is True and "already runs" in out[0]


def test_instance_name_is_confined(tmp_path):
    for bad in ("../x", "a/b", "", "A", "x" * 40):
        with pytest.raises(ConfigError):
            daemon.pidfile(tmp_path, bad)


def test_status_and_stop_without_a_daemon(tmp_path, capsys):
    assert cli.main(["--home", str(tmp_path), "status"]) == 0
    assert "not running" in capsys.readouterr().out
    assert cli.main(["--home", str(tmp_path), "stop"]) == 0
    assert "not running" in capsys.readouterr().out


def test_start_refuses_when_already_running(tmp_path, capsys):
    daemon.pidfile(tmp_path, "desk").parent.mkdir(parents=True)
    daemon.pidfile(tmp_path, "desk").write_text(str(os.getppid()))
    assert cli.main(["--home", str(tmp_path), "start"]) == 1
    assert "already runs" in capsys.readouterr().out


def test_start_reports_a_daemon_that_exits_at_once(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(__import__("pathlib").Path(__file__).resolve().parent.parent / "src"))
    monkeypatch.delenv("DESK_PG_DSN_INTAKE", raising=False)      # no connection string: serve exits
    assert cli.main(["--home", str(tmp_path), "--port", str(free_port()), "start"]) == 1
    out = capsys.readouterr().out
    assert "exited at start" in out and not daemon.pidfile(tmp_path, "desk").exists()


def test_start_status_stop_real_daemon(pgschema, tmp_path, capsys, monkeypatch):
    dsn, schema, _ = pgschema
    sep = "&" if "?" in dsn else "?"
    monkeypatch.setenv("DESK_PG_DSN_INTAKE", dsn + sep + "options=" + urllib.parse.quote(f"-c search_path={schema}"))
    monkeypatch.setenv("PYTHONPATH", str(__import__("pathlib").Path(__file__).resolve().parent.parent / "src"))   # the venv has no install
    port = free_port()
    base = ["--home", str(tmp_path), "--port", str(port)]
    assert cli.main([*base, "start"]) == 0
    try:
        pid = daemon.read_pid(tmp_path, "desk")
        assert pid and f"pid {pid}" in capsys.readouterr().out
        assert daemon.health(port)
        assert cli.main([*base, "status"]) == 0
        o = capsys.readouterr().out
        assert "running" in o and "health ok" in o
        assert "postgresql" not in (tmp_path / "logs" / "desk.log").read_text().lower()      # the DSN never reaches the log
    finally:
        assert cli.main([*base, "stop"]) == 0
    assert "stopped" in capsys.readouterr().out
    assert daemon.read_pid(tmp_path, "desk") is None and not daemon.health(port)
