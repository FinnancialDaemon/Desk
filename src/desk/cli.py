"""`desk` command line (desk.md section 2.1; verb names are PROPOSED). Exit codes: 0 ok, 2 usage or configuration error, 4 refused
(a gate, an unset owner number, no host), 5 an unexpected dependency failure. `main(argv, deps)` takes injected dependencies for tests.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import admission, config, daemon, evidence as evidence_mod, intake, retention, hosts as hosts_mod, profile as P, settings as S, tokens as T
from .clock import SystemClock
from .creds import SecretFile
from .errors import ConfigError, DeskError, Refused

try:
    from psycopg.errors import UndefinedTable as _UndefinedTable
except ImportError:                                          # pragma: no cover
    class _UndefinedTable(Exception):
        pass

PROG = "desk"


def _parse_value(name, text):
    if name in S.BOOLS:
        if text not in ("true", "false"):
            raise ConfigError(f"{name} must be true or false")
        return text == "true"
    if S.is_int_name(name):
        try:
            return int(text)
        except ValueError:
            raise ConfigError(f"{name} must be an integer") from None
    return text


def _out(obj):
    print(json.dumps(obj, indent=1, sort_keys=True, default=str))


def build(argv=None):
    ap = argparse.ArgumentParser(prog=PROG)
    ap.add_argument("--home")
    ap.add_argument("--instance", default="desk")
    ap.add_argument("--port", type=int, default=8706)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    for n in ("start", "stop", "status"):
        sub.add_parser(n)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--sample", type=int)
    r.add_argument("--max-candidates", type=int)
    pf = sub.add_parser("profile").add_subparsers(dest="sub", required=True)
    pf.add_parser("set").add_argument("file")
    pf.add_parser("use").add_argument("hash")
    pf.add_parser("show")
    pf.add_parser("list")
    st = sub.add_parser("settings").add_subparsers(dest="sub", required=True)
    s = st.add_parser("set")
    s.add_argument("name"); s.add_argument("value")
    ah = st.add_parser("api-host",
                       help="put both roles on one LLM api host (D-12)")
    ah.add_argument("--endpoint", required=True,
                    help="https URL of the chat completions endpoint")
    ah.add_argument("--credential-file", required=True,
                    help="mode-600 KEY=VALUE secrets file holding the key "
                         "(a path only, never the key)")
    ah.add_argument("--credential-var",
                    default=hosts_mod.API_CREDENTIAL_VAR,
                    help="name of the key's line (default %(default)s)")
    ah.add_argument("--ca-cert", required=True,
                    help="CA bundle of the host cert; TLS verify stays on")
    ah.add_argument("--time-limit", type=int, default=600)
    st.add_parser("show")
    st.add_parser("check")
    tk = sub.add_parser("tokens").add_subparsers(dest="sub", required=True)
    c = tk.add_parser("create")
    c.add_argument("name"); c.add_argument("--ttl"); c.add_argument("--file")
    tk.add_parser("list")
    tk.add_parser("revoke").add_argument("selector")
    tr = tk.add_parser("rotate")
    tr.add_argument("selector"); tr.add_argument("--grace"); tr.add_argument("--file")
    ta = tk.add_parser("audit")
    ta.add_argument("--failed", action="store_true"); ta.add_argument("--limit", type=int)
    ta.add_argument("--user"); ta.add_argument("--json", action="store_true")
    sub.add_parser("schema").add_subparsers(dest="sub", required=True).add_parser("install")
    sb = sub.add_parser("submissions").add_subparsers(dest="sub", required=True)
    sb.add_parser("list")
    sb.add_parser("show").add_argument("id")
    sb.add_parser("prune").add_argument("--dry-run", action="store_true")
    rn = sub.add_parser("runs").add_subparsers(dest="sub", required=True)
    rn.add_parser("list")
    rn.add_parser("show").add_argument("id")
    return ap


def _secret_file(path):
    return None if path is None else SecretFile(path)


def _store(args, role, deps):
    if deps and "store" in deps:
        return deps["store"]
    from .store import PgStore
    return PgStore(config.dsn(config.home(args.home), role))


def main(argv=None, deps=None) -> int:
    args = build().parse_args(argv)
    home = config.home(args.home)
    deps = deps or {}
    clock = deps.get("clock") or SystemClock()
    try:
        return _dispatch(args, home, deps, clock)
    except Refused as e:
        print(f"refused: {e.stop_reason}: {e.reason}", file=sys.stderr)
        return 4
    except _UndefinedTable:
        print("refused: schema_not_installed: the Desk schema is not installed in this database (run `desk schema install` as the owner)",
              file=sys.stderr)
        return 4
    except DeskError as e:
        print(f"error: {e.reason}", file=sys.stderr)
        return 2


def _dispatch(args, home: Path, deps, clock) -> int:
    cmd = args.cmd
    if cmd == "profile":
        if args.sub == "set":
            h = P.save(home, json.loads(Path(args.file).read_text()))
            print(h)
        elif args.sub == "use":
            P.use(home, args.hash)
        elif args.sub == "show":
            p = P.active(home)
            if p is None:
                print("no active profile", file=sys.stderr)
                return 4
            _out({"hash": p.hash, **p.raw})
        else:
            for h in P.list_hashes(home):
                print(h)
        return 0
    if cmd == "settings":
        st = S.Settings(home)
        if args.sub == "show":
            _out({"set": st.data, "missing_for_run": st.missing_for_run()})
        elif args.sub == "set":
            v = _parse_value(args.name, args.value)
            if args.name == "submissions_enabled" and v is True:
                admission.enable_submissions(st, _store(args, "owner", deps))
            else:
                st.set(args.name, v)
            print("restart intake to apply")
        elif args.sub == "api-host":
            # D-2026-12-26-12: both roles on one api host; the key is read
            # at runtime from the credential file, never written here.
            kv = hosts_mod.api_host_settings(
                args.endpoint, args.credential_file, args.ca_cert,
                args.time_limit, args.credential_var)
            for k, v in kv.items():
                st.set(k, v)
            # key names only, never values
            print("api-host settings written: " + ", ".join(sorted(kv)))
            print("restart intake to apply")
        else:
            host_problems = []
            hosts = deps.get("hosts")
            feeders = deps.get("feeders")
            if hosts is None and not hosts_mod.missing_keys(st):
                try:
                    hosts, feeders = hosts_mod.from_settings(st), hosts_mod.feeders_from_settings(st)
                except (Refused, ConfigError) as e:
                    print("hosts: " + e.reason, file=sys.stderr)
                    host_problems.append(e.reason)
            elif hosts is None:
                miss = hosts_mod.missing_keys(st)
                print("unset for a host: " + ", ".join(miss), file=sys.stderr)
                host_problems.append("hosts")
            if hosts is not None:                              # D45: generated from the configuration, shown here
                try:
                    _out({"network_allow_list": hosts.allow_list(feeders or {})})
                except Refused as e:
                    print("allow-list: " + e.reason, file=sys.stderr)
                    host_problems.append(e.reason)
            problems = admission.check(st, _store(args, "owner", deps), _store(args, "owner", deps).count_submit_tokens())
            for p in problems:
                print("admission: " + p, file=sys.stderr)
            miss = st.missing_for_run()
            if miss:
                print("unset for a run: " + ", ".join(miss), file=sys.stderr)
            return 4 if problems or miss or host_problems else 0
        return 0
    if cmd == "schema":
        return _schema_install(args, home, deps)
    if cmd == "tokens":
        store = _store(args, "owner", deps)
        svc = T.TokenService(store, clock)
        if args.sub == "create":
            adm = admission.token_admission(S.Settings(home), store)
            sf = _secret_file(args.file)
            tid, token = svc.create(args.name, args.ttl, admission=adm, deliver=sf)
            print(sf.path if sf else token)         # with --file the secret goes only there; otherwise shown once, never stored
        elif args.sub == "list":
            _out(svc.list())
        elif args.sub == "rotate":
            sf = _secret_file(args.file)
            _, token = svc.rotate(args.selector, args.grace, deliver=sf)
            if sf:
                print(sf.path)
            else:
                print(token)                        # shown once; never stored
                print("this is the only time the token is shown; the old secret ends after the grace", file=sys.stderr)
        elif args.sub == "audit" and (args.user is not None or args.json):
            _out(T.audit_user(svc, args.user, args.json))
        elif args.sub == "audit":
            _out([{"at": at, "token_id": tid, "action": a, "endpoint": e, "status": st}
                  for at, tid, a, e, st in svc.audit(args.failed, args.limit)])
        else:
            svc.revoke(args.selector)
        return 0
    if cmd in ("submissions", "runs"):
        store = _store(args, "owner", deps)
        if cmd == "submissions":
            if args.sub == "list":
                _out(store.list_submissions())
            elif args.sub == "prune":
                n = retention.prune(S.Settings(home), store, clock.now(), args.dry_run)
                print(f"would delete {n}" if args.dry_run else f"deleted {n}")
            else:
                row = store.get_submission(args.id)
                if row is None:
                    raise DeskError("no such submission")
                _out({k: row[k] for k in ("submission_id", "token_name", "symbol", "state", "received_at")})   # no user text exists
        elif args.sub == "list":
            _out(store.list_runs())
        else:
            row = store.get_run(args.id)
            if row is None:
                raise DeskError("no such run")
            _out(row)
        return 0
    if cmd in ("start", "stop", "status"):
        out = lambda t: print(t, flush=True)
        if cmd == "start":
            return daemon.start(home, args.instance, args.port, out)
        return daemon.stop(home, args.instance, out) if cmd == "stop" else daemon.status(home, args.instance, args.port, out)
    if cmd == "serve":
        return _serve(args, home, deps, clock)
    if cmd == "run":
        return _run(args, home, deps, clock)
    return 2


def _schema_install(args, home, deps) -> int:
    import psycopg
    from . import ddl
    conn = deps.get("schema_conn")
    opened = conn is None
    if opened:
        try:
            dsn = config.dsn(home, "owner")
        except ConfigError as e:
            raise Refused("no_owner_dsn", e.reason) from None
        conn = psycopg.connect(dsn, connect_timeout=10)
    try:
        print("created" if ddl.ensure(conn) else "unchanged")
    except psycopg.Error as e:
        raise Refused("schema_install_failed", f"{type(e).__name__}: roles desk_intake and desk_run must exist first (run the InfraSetup role script), then retry") from None
    finally:
        if opened:
            conn.close()
    return 0


def _serve(args, home, deps, clock) -> int:
    import signal
    import threading
    from .server import make_server
    if daemon.refuse_if_running(home, args.instance, lambda t: print(t, file=sys.stderr)):
        return 1
    store = _store(args, "intake", deps)
    it = intake.Intake(store, T.TokenService(store, clock), S.Settings(home), clock, lambda: P.active(home) is not None)
    srv = make_server(it, "127.0.0.1", args.port)
    daemon.write_pid(home, args.instance)
    stop = threading.Event()
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    print(f"desk intake on 127.0.0.1:{srv.server_address[1]}", file=sys.stderr, flush=True)
    try:
        stop.wait()
    finally:
        srv.shutdown(); srv.server_close(); t.join(5)
        daemon.pidfile(home, args.instance).unlink(missing_ok=True)
    return 0


def _run(args, home, deps, clock) -> int:
    from .outbox import Outbox
    from .pipeline import RunJob
    started_by = "owner" if (sys.stdin.isatty() and os.environ.get("DESK_STARTED_BY") != "scheduler") else "scheduler"
    if deps.get("started_by"):
        started_by = deps["started_by"]
    if args.dry_run and started_by != "owner":
        raise Refused("dry_run_owner_only", "a dry run is started only by the owner at the shell")
    st = S.Settings(home)
    host, source = deps.get("host"), deps.get("source")
    if host is None:
        host = hosts_mod.from_settings(st)                  # refuses naming every unset key (missing_setting:<first>)
    if source is None:
        source = evidence_mod.from_settings(st)             # refuses naming the feeder_token_file.* key that is unset or unusable
    store = _store(args, "run", deps)
    job = RunJob(store, st, source, host, clock, Outbox(home), P.active(home), instance_id=args.instance)
    res = job.run("dry" if args.dry_run else "real", started_by, sample=args.sample, max_candidates=args.max_candidates)
    _out({"run_id": res.run_id, "kind": res.kind, "stop_reason": res.stop_reason, "complete": res.complete, "candidates": res.candidates,
          "filed": res.filed})
    return 0 if res.stop_reason == "done" else 4
