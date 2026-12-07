"""The Desk imports no other component (RULES D1) and no float() in money code."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "desk"
FORBIDDEN = {"datafeeder", "newsfeeder", "eventhub", "analysts", "registrar", "predictor", "screener", "trading", "finn", "labelling"}


def _imports(f):
    for node in ast.walk(ast.parse(f.read_text())):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_no_forbidden_imports():
    bad = [(f.name, n) for f in SRC.rglob("*.py") for n in _imports(f) if n.split(".")[0] in FORBIDDEN]
    assert not bad, bad


def test_no_float_calls():
    bad = []
    for f in SRC.rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "float":
                bad.append(f.name)
    assert not bad, bad


def test_model_side_modules_have_no_network_imports():
    """The model session reaches only the Toolkit; the code that builds prompts, validates and meters opens no socket."""
    net = {"socket", "http", "urllib", "ssl", "requests", "ftplib", "smtplib", "asyncio"}
    for name in ("toolkit.py", "prompts.py", "validator.py", "draft.py", "snapshot.py", "meter.py", "pipeline.py", "bundle.py", "host.py"):
        f = SRC / name
        if f.exists():
            assert not [n for n in _imports(f) if n.split(".")[0] in net], name


def test_intake_daemon_modules_hold_no_credential_model_or_outbound_code():
    """desk.md section 2: the intake daemon has no LLM credential, no model call and no outbound call."""
    outbound = {"urllib", "ssl", "requests", "smtplib", "ftplib", "http.client", "asyncio"}
    forbidden_internal = {"creds", "host", "pipeline", "prompts", "toolkit", "meter", "validator", "outbox", "bundle", "evidence"}
    for name in ("intake.py", "server.py", "tokens.py"):
        for n in _imports(SRC / name):
            assert n.split(".")[0] not in outbound and n not in outbound, (name, n)
        text = (SRC / name).read_text()
        for m in forbidden_internal:
            assert f"from .{m} " not in text and f"from . import {m}" not in text, (name, m)
