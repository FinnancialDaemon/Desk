"""PostgreSQL store over the `desk` database (desk.md section 3). One short connection per operation; transactions are explicit.
`PgStore(dsn, schema=None)`: `schema` is for tests (a throwaway schema on the search path). The same method set is implemented
in memory by tests/memstore.py and both are run against one contract test."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb


class PgStore:
    def __init__(self, dsn: str, schema: str | None = None):
        self.dsn, self.schema = dsn, schema

    def _conn(self):
        kw = {"options": f"-c search_path={self.schema}"} if self.schema else {}
        return psycopg.connect(self.dsn, connect_timeout=10, **kw)

    def _one(self, sql, args=()):
        with self._conn() as c:
            cur = c.execute(sql, args)
            return cur.fetchone()

    def _all(self, sql, args=()):
        with self._conn() as c:
            return c.execute(sql, args).fetchall()

    def _do(self, sql, args=()):
        with self._conn() as c:
            c.execute(sql, args)

    # submissions -----------------------------------------------------------------------------------------------------------
    def admit_submission(self, token_name, symbol, now, limit, window_start):
        """One transaction: an identical open (token, symbol) returns its id; else over the quota inserts nothing; else inserts
        queued. -> ('existing'|'created'|'over_quota', submission_id|None)."""
        with self._conn() as c:
            c.execute("SELECT set_config('desk.token_name', %s, true)", (token_name,))
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (token_name,))
            row = c.execute("SELECT submission_id FROM submission WHERE token_name=%s AND symbol=%s AND state IN ('queued','analyzing') "
                            "ORDER BY received_at LIMIT 1", (token_name, symbol)).fetchone()
            if row:
                return "existing", str(row[0])
            n = c.execute("SELECT count(*) FROM submission WHERE token_name=%s AND received_at >= %s", (token_name, window_start)).fetchone()[0]
            if n >= limit:
                return "over_quota", None
            sid = uuid.uuid4()
            c.execute("INSERT INTO submission (submission_id, symbol, token_name, received_at) VALUES (%s,%s,%s,%s)", (sid, symbol, token_name, now))
            return "created", str(sid)

    def get_submission(self, submission_id, token_name=None):
        try:
            sid = uuid.UUID(str(submission_id))
        except ValueError:
            return None
        with self._conn() as c:
            if token_name is not None:
                c.execute("SELECT set_config('desk.token_name', %s, true)", (token_name,))
            q = "SELECT submission_id, symbol, token_name, received_at, state, result, thesis_id, profile_hash FROM submission WHERE submission_id=%s"
            args = [sid]
            if token_name is not None:
                q += " AND token_name=%s"
                args.append(token_name)
            r = c.execute(q, args).fetchone()
        return None if r is None else dict(zip(("submission_id", "symbol", "token_name", "received_at", "state", "result", "thesis_id", "profile_hash"),
                                               (str(r[0]), *r[1:])))

    def queued_submissions(self, limit):
        rows = self._all("SELECT submission_id, symbol FROM submission WHERE state='queued' ORDER BY received_at LIMIT %s", (limit,))
        return [{"submission_id": str(a), "symbol": b} for a, b in rows]

    def set_submission(self, submission_id, state, result=None, thesis_id=None, profile_hash=None):
        self._do("UPDATE submission SET state=%s, result=%s, thesis_id=%s, profile_hash=%s, updated_at=now() WHERE submission_id=%s",
                 (state, None if result is None else Jsonb(result), thesis_id, profile_hash, uuid.UUID(str(submission_id))))

    def list_submissions(self, limit=100):
        rows = self._all("SELECT submission_id, token_name, symbol, state, received_at FROM submission ORDER BY received_at DESC LIMIT %s", (limit,))
        return [{"submission_id": str(a), "token_name": b, "symbol": c, "state": d, "received_at": e} for a, b, c, d, e in rows]

    def prune_submissions(self, before, states, dry_run=False):
        with self._conn() as c:
            if dry_run:
                return c.execute("SELECT count(*) FROM submission WHERE received_at < %s AND state = ANY(%s)", (before, list(states))).fetchone()[0]
            return c.execute("DELETE FROM submission WHERE received_at < %s AND state = ANY(%s)", (before, list(states))).rowcount

    # runs, usage ------------------------------------------------------------------------------------------------------------
    def insert_run(self, run_id, kind, started_at, profile_hash):
        self._do("INSERT INTO run (run_id, kind, started_at, profile_hash) VALUES (%s,%s,%s,%s)", (uuid.UUID(run_id), kind, started_at, profile_hash))

    def set_run_hosts(self, run_id, hosts):
        from psycopg.types.json import Jsonb
        self._do("UPDATE run SET hosts=%s WHERE run_id=%s", (Jsonb(hosts), uuid.UUID(run_id)))

    def finish_run(self, run_id, finished_at, complete, stop_reason, candidates, filed, published):
        self._do("UPDATE run SET finished_at=%s, complete=%s, stop_reason=%s, candidates=%s, filed=%s, published=%s WHERE run_id=%s",
                 (finished_at, complete, stop_reason, candidates, filed, published, uuid.UUID(run_id)))

    def get_run(self, run_id):
        r = self._one("SELECT run_id, kind, started_at, finished_at, profile_hash, complete, stop_reason, candidates, filed, published, hosts FROM run WHERE run_id=%s",
                      (uuid.UUID(run_id),))
        return None if r is None else dict(zip(("run_id", "kind", "started_at", "finished_at", "profile_hash", "complete", "stop_reason",
                                                "candidates", "filed", "published", "hosts"), (str(r[0]), *r[1:])))

    def list_runs(self, limit=50):
        return [self.get_run(str(r[0])) for r in self._all("SELECT run_id FROM run ORDER BY started_at DESC LIMIT %s", (limit,))]

    def has_dry_run(self):
        return self._one("SELECT 1 FROM run WHERE kind='dry' AND stop_reason='done' LIMIT 1") is not None

    def add_usage(self, run_id, role, pool, provider, candidate_ref, tokens_in, tokens_out, cost, at):
        self._do("INSERT INTO usage (run_id, role, pool, provider, candidate_ref, tokens_in, tokens_out, cost, at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                 (uuid.UUID(run_id), role, pool, provider, candidate_ref, tokens_in, tokens_out, cost, at))

    def usage_sum(self, pool, provider, since):
        return self._one("SELECT coalesce(sum(cost),0) FROM usage WHERE pool=%s AND provider=%s AND at >= %s", (pool, provider, since))[0]

    def run_usage_sum(self, run_id):
        return self._one("SELECT coalesce(sum(cost),0) FROM usage WHERE run_id=%s", (uuid.UUID(run_id),))[0]

    def usage_rows(self, run_id):
        rows = self._all("SELECT role, pool, provider, candidate_ref, cost FROM usage WHERE run_id=%s ORDER BY at", (uuid.UUID(run_id),))
        return [dict(zip(("role", "pool", "provider", "candidate_ref", "cost"), r)) for r in rows]

    # processed, dry figures -------------------------------------------------------------------------------------------------
    def processed_refs(self, profile_hash):
        return {r[0] for r in self._all("SELECT candidate_ref FROM processed WHERE profile_hash=%s", (profile_hash,))}

    def mark_processed(self, candidate_ref, profile_hash, run_id, outcome):
        self._do("INSERT INTO processed (candidate_ref, profile_hash, run_id, outcome) VALUES (%s,%s,%s,%s) "
                 "ON CONFLICT (candidate_ref, profile_hash) DO NOTHING", (candidate_ref, profile_hash, uuid.UUID(run_id), outcome))

    def add_dry_figure(self, run_id, pool, provider, role, samples, mean_cost, p95_cost):
        self._do("INSERT INTO dry_run_figures (run_id, pool, provider, role, samples, mean_cost, p95_cost) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                 (uuid.UUID(run_id), pool, provider, role, samples, mean_cost, p95_cost))

    def latest_dry_figures(self):
        rows = self._all("SELECT f.pool, f.provider, f.role, f.samples, f.mean_cost, f.p95_cost FROM dry_run_figures f "
                         "WHERE f.run_id = (SELECT r.run_id FROM run r WHERE r.kind='dry' AND r.run_id IN (SELECT run_id FROM dry_run_figures) "
                         "ORDER BY r.started_at DESC LIMIT 1)")
        return [dict(zip(("pool", "provider", "role", "samples", "mean_cost", "p95_cost"), r)) for r in rows]

    # tokens ----------------------------------------------------------------------------------------------------------------
    def insert_token(self, row):
        self._do("INSERT INTO token (id, name, scopes, secret_sha256, created_at, expires_at, revoked_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                 (row["id"], row["name"], row["scopes"], row["secret_sha256"], row["created_at"], row["expires_at"], row["revoked_at"]))

    _TOK = "SELECT id, name, scopes, secret_sha256, created_at, expires_at, revoked_at, prev_sha256, prev_valid_until FROM token"

    @staticmethod
    def _tok(r):
        return dict(zip(("id", "name", "scopes", "secret_sha256", "created_at", "expires_at", "revoked_at", "prev_sha256",
                         "prev_valid_until"), r))

    def get_token(self, token_id):
        r = self._one(self._TOK + " WHERE id=%s", (token_id,))
        return None if r is None else self._tok(r)

    def list_tokens(self):
        return [self._tok(r) for r in self._all(self._TOK + " ORDER BY created_at")]

    def name_taken(self, name):
        return self._one("SELECT 1 FROM token WHERE name=%s", (name,)) is not None

    def count_submit_tokens(self):
        return self._one("SELECT count(*) FROM token WHERE 'submit' = ANY(scopes) AND revoked_at IS NULL")[0]

    def revoke_token(self, token_id, at):
        self._do("UPDATE token SET revoked_at=%s WHERE id=%s", (at, token_id))

    def set_rotated(self, token_id, secret_sha256, prev_sha256, prev_valid_until, expires_at):
        self._do("UPDATE token SET secret_sha256=%s, prev_sha256=%s, prev_valid_until=%s, expires_at=%s WHERE id=%s",
                 (secret_sha256, prev_sha256, prev_valid_until, expires_at, token_id))

    def insert_token_audited(self, row, at):
        """The token row and its `create` audit row in ONE transaction."""
        with self._conn() as c:
            c.execute("INSERT INTO token (id, name, scopes, secret_sha256, created_at, expires_at, revoked_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                      (row["id"], row["name"], row["scopes"], row["secret_sha256"], row["created_at"], row["expires_at"], row["revoked_at"]))
            c.execute("INSERT INTO token_audit (at, token_id, action, endpoint, status) VALUES (%s,%s,'create',NULL,NULL)", (at, row["id"]))

    def rotate_token_audited(self, token_id, secret_sha256, prev_sha256, prev_valid_until, expires_at, at):
        """The new secret and its `rotate` audit row in ONE transaction."""
        with self._conn() as c:
            c.execute("UPDATE token SET secret_sha256=%s, prev_sha256=%s, prev_valid_until=%s, expires_at=%s WHERE id=%s",
                      (secret_sha256, prev_sha256, prev_valid_until, expires_at, token_id))
            c.execute("INSERT INTO token_audit (at, token_id, action, endpoint, status) VALUES (%s,%s,'rotate',NULL,NULL)", (at, token_id))

    def add_audit(self, at, token_id, action, endpoint, status):
        self._do("INSERT INTO token_audit (at, token_id, action, endpoint, status) VALUES (%s,%s,%s,%s,%s)", (at, token_id, action, endpoint, status))

    def audit_rows(self, failed_only, limit):
        where = "WHERE action NOT IN ('create','rotate','revoke','call') OR status >= 400" if failed_only else ""
        lim = "LIMIT %s" if limit else ""
        rows = self._all(f"SELECT at, token_id, action, endpoint, status FROM (SELECT * FROM token_audit {where} ORDER BY seq DESC {lim}) t ORDER BY seq",
                         (limit,) if limit else ())
        return [tuple(r) for r in rows]
