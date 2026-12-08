"""In-memory twin of desk.store.PgStore (same method set, one lock), for offline tests. tests/test_store_contract.py runs both."""
import threading
import uuid
from decimal import Decimal


class MemStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.subs, self.runs, self.usage, self.proc, self.dry, self.tokens = {}, {}, [], {}, [], {}
        self.audit = []

    def admit_submission(self, token_name, symbol, now, limit, window_start):
        with self.lock:
            for s in sorted(self.subs.values(), key=lambda s: s["received_at"]):
                if s["token_name"] == token_name and s["symbol"] == symbol and s["state"] in ("queued", "analyzing"):
                    return "existing", s["submission_id"]
            if sum(1 for s in self.subs.values() if s["token_name"] == token_name and s["received_at"] >= window_start) >= limit:
                return "over_quota", None
            sid = str(uuid.uuid4())
            self.subs[sid] = {"submission_id": sid, "symbol": symbol, "token_name": token_name, "received_at": now, "state": "queued",
                              "result": None, "thesis_id": None, "profile_hash": None}
            return "created", sid

    def get_submission(self, submission_id, token_name=None):
        try:
            sid = str(uuid.UUID(str(submission_id)))
        except ValueError:
            return None
        s = self.subs.get(sid)
        if s is None or (token_name is not None and s["token_name"] != token_name):
            return None
        return dict(s)

    def queued_submissions(self, limit):
        with self.lock:
            q = sorted((s for s in self.subs.values() if s["state"] == "queued"), key=lambda s: s["received_at"])
            return [{"submission_id": s["submission_id"], "symbol": s["symbol"]} for s in q[:limit]]

    def set_submission(self, submission_id, state, result=None, thesis_id=None, profile_hash=None):
        with self.lock:
            self.subs[str(submission_id)].update(state=state, result=result, thesis_id=thesis_id, profile_hash=profile_hash)

    def list_submissions(self, limit=100):
        return [{k: s[k] for k in ("submission_id", "token_name", "symbol", "state", "received_at")}
                for s in sorted(self.subs.values(), key=lambda s: s["received_at"], reverse=True)[:limit]]

    def insert_run(self, run_id, kind, started_at, profile_hash):
        self.runs[run_id] = {"run_id": run_id, "kind": kind, "started_at": started_at, "finished_at": None, "profile_hash": profile_hash,
                             "complete": None, "stop_reason": None, "candidates": None, "filed": None, "published": None, "hosts": None}

    def set_run_hosts(self, run_id, hosts):
        self.runs[run_id]["hosts"] = hosts

    def finish_run(self, run_id, finished_at, complete, stop_reason, candidates, filed, published):
        self.runs[run_id].update(finished_at=finished_at, complete=complete, stop_reason=stop_reason, candidates=candidates, filed=filed, published=published)

    def get_run(self, run_id):
        r = self.runs.get(run_id)
        return None if r is None else dict(r)

    def list_runs(self, limit=50):
        return [dict(r) for r in sorted(self.runs.values(), key=lambda r: r["started_at"], reverse=True)[:limit]]

    def has_dry_run(self):
        return any(r["kind"] == "dry" and r["stop_reason"] == "done" for r in self.runs.values())

    def add_usage(self, run_id, role, pool, provider, candidate_ref, tokens_in, tokens_out, cost, at):
        self.usage.append({"run_id": run_id, "role": role, "pool": pool, "provider": provider, "candidate_ref": candidate_ref,
                           "cost": Decimal(cost), "at": at})

    def usage_sum(self, pool, provider, since):
        return sum((u["cost"] for u in self.usage if u["pool"] == pool and u["provider"] == provider and u["at"] >= since), Decimal(0))

    def run_usage_sum(self, run_id):
        return sum((u["cost"] for u in self.usage if u["run_id"] == run_id), Decimal(0))

    def usage_rows(self, run_id):
        return [{k: u[k] for k in ("role", "pool", "provider", "candidate_ref", "cost")} for u in self.usage if u["run_id"] == run_id]

    def processed_refs(self, profile_hash):
        return {r for (r, h) in self.proc if h == profile_hash}

    def mark_processed(self, candidate_ref, profile_hash, run_id, outcome):
        self.proc.setdefault((candidate_ref, profile_hash), (run_id, outcome))

    def add_dry_figure(self, run_id, pool, provider, role, samples, mean_cost, p95_cost):
        self.dry.append({"run_id": run_id, "pool": pool, "provider": provider, "role": role, "samples": samples,
                         "mean_cost": Decimal(mean_cost), "p95_cost": Decimal(p95_cost)})

    def latest_dry_figures(self):
        ids = {d["run_id"] for d in self.dry}
        runs = sorted((self.runs[i] for i in ids if i in self.runs), key=lambda r: r["started_at"])
        if not runs:
            return []
        last = runs[-1]["run_id"]
        return [{k: d[k] for k in ("pool", "provider", "role", "samples", "mean_cost", "p95_cost")} for d in self.dry if d["run_id"] == last]

    def insert_token(self, row):
        self.tokens[row["id"]] = dict(row)

    def get_token(self, token_id):
        r = self.tokens.get(token_id)
        return None if r is None else dict(r)

    def list_tokens(self):
        return [dict(r) for r in sorted(self.tokens.values(), key=lambda r: r["created_at"])]

    def name_taken(self, name):
        return any(t["name"] == name for t in self.tokens.values())

    def count_submit_tokens(self):
        return sum(1 for t in self.tokens.values() if "submit" in t["scopes"] and t["revoked_at"] is None)

    def revoke_token(self, token_id, at):
        self.tokens[token_id]["revoked_at"] = at

    def set_rotated(self, token_id, secret_sha256, prev_sha256, prev_valid_until, expires_at):
        self.tokens[token_id].update(secret_sha256=secret_sha256, prev_sha256=prev_sha256, prev_valid_until=prev_valid_until, expires_at=expires_at)

    def insert_token_audited(self, row, at):
        snap = (dict(self.tokens), list(self.audit))
        try:
            self.insert_token(row)
            self.add_audit(at, row["id"], "create", None, None)
        except BaseException:
            self.tokens, self.audit = snap
            raise

    def rotate_token_audited(self, token_id, secret_sha256, prev_sha256, prev_valid_until, expires_at, at):
        snap = ({k: dict(v) for k, v in self.tokens.items()}, list(self.audit))
        try:
            self.set_rotated(token_id, secret_sha256, prev_sha256, prev_valid_until, expires_at)
            self.add_audit(at, token_id, "rotate", None, None)
        except BaseException:
            self.tokens, self.audit = snap
            raise

    def add_audit(self, at, token_id, action, endpoint, status):
        self.audit.append((at, token_id, action, endpoint, status))

    def audit_rows(self, failed_only, limit):
        rows = [r for r in self.audit if not failed_only or r[2] not in ("create", "rotate", "revoke", "call") or (r[4] or 0) >= 400]
        return rows[-limit:] if limit else rows

    def prune_submissions(self, before, states, dry_run=False):
        with self.lock:
            ids = [k for k, v in self.subs.items() if v["received_at"] < before and v["state"] in states]
            if not dry_run:
                for k in ids:
                    del self.subs[k]
            return len(ids)
