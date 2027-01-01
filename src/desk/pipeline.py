"""The run job (desk.md section 5). One run, in order: gates, pick, evidence snapshot, Analyst, Validator, Counsel (bounded revisions),
file, update. Nothing here publishes: only Registrar-Hub's ingest announces a thesis.

Decisions this code takes where desk.md is silent (all PROPOSED, listed in the report):
- submissions are picked before Screener ideas (a person is waiting); the pool split is two owner numbers, never borrowed;
- a draft that fails the Validator gets ONE automatic re-ask; a second failure ends the candidate `invalid`;
- a Counsel reply that is not a valid verdict gets one re-ask, then the candidate ends `invalid` with no thesis filed;
- `reject` is final; `require_changes` past the owner's revision rounds ends the candidate `rejected` (the dissent stays in the bundle);
- caps stop the whole run (desk.md), the candidate in progress is abandoned and stays pending, nothing partial is filed;
- a dry run samples N candidates per pool, ignores caps and `processed`, and writes only `run`, `usage` and `dry_run_figures`."""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from decimal import ROUND_UP, Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext

from . import bundle as B
from . import gates, prompts
from . import snapshot as SN
from . import validator as V
from .draft import DraftError, check_schema, check_verdict, parse_json_object
from .errors import ConfigError, DeskError, FeederError, NotFound, Refused
from .host import HostStop, Usage
from .meter import CapStop, Meter

log = logging.getLogger("desk")
STATES = {"approved", "rejected", "discarded", "invalid", "not_covered"}


@dataclass
class Candidate:
    ref: str                  # processed key: 'scr:<idea id>' or 'sub:<submission id>'
    pool: str                 # 'system' | 'submission'
    origin: str               # 'system' | 'user'
    symbol: str
    submission_id: str | None = None
    idea_id: str | None = None   # the Hub's idea id (never the submission id)


@dataclass
class RunResult:
    run_id: str
    kind: str
    stop_reason: str
    complete: bool
    candidates: int = 0
    filed: int = 0
    outcomes: dict = field(default_factory=dict)
    figures: list = field(default_factory=list)


class RunJob:
    def __init__(self, store, settings, source, host, clock, outbox, profile, instance_id: str = "desk", home=None):
        self.store, self.settings, self.source, self.host, self.clock = store, settings, source, host, clock
        self.outbox, self.profile, self.instance_id = outbox, profile, instance_id
        self.analyst_role, self.counsel_role = prompts.load_role("analyst"), prompts.load_role("counsel")

    # ---------------------------------------------------------------------------------------------------------------------
    def run(self, kind: str = "real", started_by: str = "scheduler", sample: int | None = None, max_candidates: int | None = None) -> RunResult:
        if kind == "dry" and started_by != "owner":
            raise Refused("dry_run_owner_only", "a dry run is started only by the owner at the shell, never by the scheduler or a request")
        if kind == "dry" and (not isinstance(sample, int) or isinstance(sample, bool) or sample < 1):
            raise Refused("missing_setting:sample", "a dry run needs --sample N (the owner's number; no default)")
        run_id = str(uuid.uuid4())
        ph = self.profile.hash if self.profile else "none"
        self.store.insert_run(run_id, kind, self.clock.now(), ph)
        res = RunResult(run_id, kind, "done", True)
        self.kind = kind
        describe = getattr(self.host, "describe", None)
        try:
            if describe is not None:                                  # which host and which working-directory hash made this run
                self.store.set_run_hosts(run_id, describe())
        except Refused as e:
            return self._finish(res, e.stop_reason, False)
        except ConfigError as e:
            log.warning("run %s: host configuration refused: %s", run_id, e.reason)
            return self._finish(res, "host_config", False)
        try:
            if kind == "real":
                gates.check_real(self.settings, self.profile, self.store, self.host)
            else:
                gates.check_dry(self.settings, self.profile, self.host)
        except Refused as e:
            return self._finish(res, e.stop_reason, False)
        meter = Meter(self.store, self.settings, self.clock, run_id, enforce_caps=(kind == "real"))
        try:
            cands = self._pick(kind, sample, max_candidates)
        except FeederError:
            return self._finish(res, "feeder_unavailable", False)
        res.candidates = len(cands)
        costs: dict = {}
        timed_out = 0
        try:
            for c in cands:
                try:
                    self._process(c, kind, run_id, meter, res, costs)
                except HostStop as e:
                    if e.stop_reason != "host_timeout":
                        raise
                    timed_out += 1
                    res.outcomes[c.ref] = "host_timeout"
                    log.warning("run %s: skipping %s (%s) after host_timeout; left queued/unmarked for next run",
                                run_id, c.symbol, c.ref)
        except (CapStop, HostStop) as e:
            res.stop_reason = e.stop_reason
        except FeederError:
            res.complete, res.stop_reason = False, "feeder_unavailable"
        if timed_out and res.stop_reason == "done":
            res.stop_reason = "host_timeout"
        if kind == "dry" and res.stop_reason == "done":
            self._dry_figures(run_id, costs, res)
        log.info("run %s kind=%s candidates=%d filed=%d stop=%s", run_id, kind, res.candidates, res.filed, res.stop_reason)
        return self._finish(res, res.stop_reason, res.complete)

    def _finish(self, res: RunResult, stop_reason: str, complete: bool) -> RunResult:
        res.stop_reason, res.complete = stop_reason, complete
        self.store.finish_run(res.run_id, self.clock.now(), complete, stop_reason, res.candidates, res.filed, 0)
        return res

    # ---------------------------------------------------------------------------------------------------------------------
    def _pick(self, kind, sample, max_candidates) -> list[Candidate]:
        ph = self.profile.hash
        if kind == "dry":
            n_sub = n_sys = sample
        else:
            n_sub, n_sys = self.settings.int("max_candidates_submission"), self.settings.int("max_candidates_system")
            if max_candidates is not None:
                n_sub, n_sys = min(n_sub, max_candidates), min(n_sys, max_candidates)
        out = [Candidate(f"sub:{s['submission_id']}", "submission", "user", s["symbol"], submission_id=s["submission_id"],
                         idea_id="idea-" + uuid.uuid4().hex) for s in self.store.queued_submissions(n_sub)]
        done = set() if kind == "dry" else self.store.processed_refs(ph)
        picked = 0
        for i in self.source.ideas():
            ref = f"scr:{i['idea_id']}"
            if ref in done or picked >= n_sys:
                continue
            out.append(Candidate(ref, "system", "system", i["symbol"], idea_id=f"scr-{i['idea_id']}"))
            picked += 1
        return out

    # ---------------------------------------------------------------------------------------------------------------------
    def _process(self, c: Candidate, kind: str, run_id: str, meter: Meter, res: RunResult, costs: dict) -> None:
        real = kind == "real"
        try:
            if c.pool == "submission" and not self.source.in_universe(c.symbol):
                if real:
                    self.store.set_submission(c.submission_id, "not_covered", {"feedback": [], "untrusted": True, "note": "not_covered"},
                                              None, self.profile.hash)
                res.outcomes[c.ref] = "not_covered"
                return
            if real and c.submission_id:
                self.store.set_submission(c.submission_id, "analyzing")
            snap = SN.build(self.source, c.symbol)
            lookback = (self.profile.raw.get("vix_lookback_sessions", 20)
                        if self.profile else 20)
            snap = SN.with_regime(snap, SN.regime_block(self.source, "_VIX", lookback))
        except FeederError:
            self._restore(c, real)
            raise
        except (NotFound, DeskError) as e:
            if isinstance(e, DeskError):
                log.warning("skipping %s (%s): %s", c.symbol, c.ref, e)
            if real and c.submission_id:
                self.store.set_submission(c.submission_id, "not_covered", {"feedback": [], "untrusted": True, "note": str(e)}, None, self.profile.hash)
            res.outcomes[c.ref] = "no_data"
            if real:
                self.store.mark_processed(c.ref, self.profile.hash, run_id, "no_data")
            return
        try:
            outcome = self._analyse(c, snap, meter, costs)
        except (CapStop, HostStop, FeederError):
            self._restore(c, real)
            raise
        res.outcomes[c.ref] = outcome["state"]
        if not real:
            return
        b = B.build(outcome["idea"], outcome["drafts"], outcome["verdicts"], outcome["thesis"])
        self.outbox.write(run_id, res.filed + 1, b, self.instance_id)
        res.filed += 1
        if c.submission_id:
            self.store.set_submission(c.submission_id, outcome["state"], outcome["result"], b["thesis"]["thesis_id"] if b["thesis"] else None,
                                      self.profile.hash)
        self.store.mark_processed(c.ref, self.profile.hash, run_id, outcome["state"])

    def _restore(self, c: Candidate, real: bool):
        if real and c.submission_id:
            self.store.set_submission(c.submission_id, "queued")

    # ---------------------------------------------------------------------------------------------------------------------
    def _call(self, role: str, c: Candidate, prompt: str, meter: Meter, costs: dict) -> str:
        analyst_v, counsel_v = self.settings.vendors()
        vendor = analyst_v if role == "analyst" else counsel_v
        meter.check(c.pool, vendor)
        from .toolkit import Toolkit
        result = self.host.run_session(role, vendor, prompt, Toolkit(self.source))
        usage = self._priced(result.usage, vendor)
        if usage is None or usage.cost is None:
            # no cost the host reported and no owner's price to convert its tokens: not metered. A real run is refused (the call happened:
            # charged the per-call maximum, never zero); a dry run cannot measure from it either. Nothing is filed from this call.
            if self.kind == "real":
                meter.record(role, c.pool, vendor, c.ref, None)
            raise HostStop("unmetered_host", "the host reported no cost and no price is set for its tokens: not a measured run (set price_in_per_mtok and price_out_per_mtok for the vendor)")
        cost = meter.record(role, c.pool, vendor, c.ref, usage)
        key = (c.pool, vendor, role)
        costs.setdefault(c.ref, {}).setdefault(key, Decimal(0))
        costs[c.ref][key] += cost
        return result.text

    def _priced(self, u, vendor):
        """The host's own cost when it reports one; else both token counts times the owner's per-million prices; else no cost."""
        if u is None or u.cost is not None:
            return u
        if u.tokens_in is None or u.tokens_out is None:
            return u
        p_in, p_out = self.settings.price("in", vendor), self.settings.price("out", vendor)
        if p_in is None or p_out is None:
            return u
        try:
            with localcontext(Context(prec=400, rounding=ROUND_UP, traps=[InvalidOperation, DivisionByZero, Overflow])):
                cost = (Decimal(u.tokens_in) * p_in + Decimal(u.tokens_out) * p_out) / Decimal(1_000_000)   # exact, then UP to 6 places
                cost = cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)
        except ArithmeticError:
            return Usage(u.tokens_in, u.tokens_out, None)          # a figure too large to price is unmetered
        return Usage(u.tokens_in, u.tokens_out, cost)

    def _analyst_draft(self, c, snap, meter, costs, n, feedback):
        """One Analyst call and its validation -> {n, raw, body, validator}. A reply that is not a JSON object is a V1 failure."""
        text = self._call("analyst", c, prompts.analyst_prompt(self.analyst_role, {"origin": c.origin}, snap,
                                                              self.profile, feedback), meter, costs)
        try:
            raw = parse_json_object(text)
        except DraftError:
            raw = None
        served = SN.with_served(snap, self.source.served)
        report = V.validate(raw if raw is not None else {"unparseable": 1}, served, self.profile)
        return {"n": n, "raw": raw, "body": B.filed_body(raw, report), "validator": report}

    def _v1_hint(self, c, snap, d) -> dict | None:
        """Log and return a V1 hint when V1 failed or the reply was unparseable."""
        failed = [r for r in d["validator"]["rules"] if not r["passed"]]
        if d["raw"] is not None and any(r["rule"] == "V1" for r in failed):
            try:
                check_schema(d["raw"], snap.symbol, snap.plan_date, self.profile)
            except DraftError as e:
                log.warning("V1 schema error on %s draft %d: %s", c.symbol, d["n"], e)
                return {"rule": "V1", "hint": str(e)[:240]}
        elif d["raw"] is None:
            log.warning("V1 unparseable reply on %s draft %d", c.symbol, d["n"])
            return {"rule": "V1", "hint": "reply was not a valid JSON object"}
        return None

    def _valid_draft(self, c, snap, meter, costs, drafts, feedback):
        """Ask the Analyst; on an invalid draft re-ask ONCE with the failed rule ids. Returns the last draft (valid or not)."""
        d = self._analyst_draft(c, snap, meter, costs, len(drafts) + 1, feedback)
        drafts.append(d)
        if not d["validator"]["valid"]:
            failed = [{"rule": r["rule"], "detail": r["detail"]} for r in d["validator"]["rules"] if not r["passed"]]
            hint = self._v1_hint(c, snap, d)
            if hint is not None:
                failed.append(hint)
            d = self._analyst_draft(c, snap, meter, costs, len(drafts) + 1, {"validator_failed": failed, "note": "fix and answer again"})
            drafts.append(d)
            if not d["validator"]["valid"]:
                self._v1_hint(c, snap, d)
        return d

    def _counsel(self, c, snap, meter, costs, draft, round_):
        prompt = prompts.counsel_prompt(self.counsel_role, {"origin": c.origin}, snap, draft["raw"], draft["validator"], round_)
        for _ in range(2):
            text = self._call("counsel", c, prompt, meter, costs)
            try:
                return check_verdict(parse_json_object(text), round_, self.profile)
            except DraftError:
                continue
        return None

    def _analyse(self, c: Candidate, snap, meter, costs) -> dict:
        drafts, verdicts = [], []
        max_rev = self.settings.int("revision_rounds_max")
        d = self._valid_draft(c, snap, meter, costs, drafts, None)
        state, thesis_draft, approved, round_ = None, None, False, 1
        while True:
            if not d["validator"]["valid"]:
                state = "invalid"
                break
            if d["body"]["decision"] == "DISCARD":
                state = "discarded"
                break
            v = self._counsel(c, snap, meter, costs, d, round_)
            if v is None:
                state = "invalid"
                break
            verdicts.append({"draft_n": d["n"], "round": round_, "verdict": v["verdict"], "concerns": v["concerns"]})
            thesis_draft = d
            if v["verdict"] == "approve":
                state, approved = "approved", True
                break
            if v["verdict"] == "reject" or round_ > max_rev:
                state = "rejected"
                break
            round_ += 1
            d = self._valid_draft(c, snap, meter, costs, drafts, {"counsel_concerns": v["concerns"], "round": round_ - 1})
            thesis_draft = None
        thesis = None
        if thesis_draft is not None and state in ("approved", "rejected"):
            thesis = {"draft_n": thesis_draft["n"], "approved": approved,
                      "snapshot": {"reference_price": str(snap.reference_price), "bars_as_of": snap.bars_as_of.strftime("%Y-%m-%dT%H:%M:%SZ")}}
        visibility = "public" if (c.origin == "system" or approved) else "submitter"
        idea = {"idea_id": c.idea_id, "origin": c.origin, "symbol": snap.symbol, "benchmark": snap.benchmark,
                "plan_date": snap.plan_date.isoformat(), "bars_as_of": snap.bars_as_of.strftime("%Y-%m-%dT%H:%M:%SZ"), "visibility": visibility}
        failed = sorted({r["rule"] for dd in drafts for r in dd["validator"]["rules"] if not r["passed"]}) if state == "invalid" else []
        feedback = [x for v in verdicts for x in v["concerns"]]
        reasons = list(drafts[-1]["body"].get("reasons", [])) if state == "discarded" else []
        result = {"feedback": feedback, "reasons": reasons, "failed_rules": failed, "untrusted": True}
        return {"state": state, "idea": idea, "drafts": [{k: x[k] for k in ("n", "body", "validator")} for x in drafts], "verdicts": verdicts,
                "thesis": thesis, "result": result}

    # ---------------------------------------------------------------------------------------------------------------------
    def _dry_figures(self, run_id, costs, res):
        per: dict = {}
        for ref, by in costs.items():
            for key, cost in by.items():
                per.setdefault(key, []).append(cost)
        for (pool, provider, role), xs in sorted(per.items()):
            xs = sorted(xs)
            mean = sum(xs, Decimal(0)) / len(xs)
            p95 = xs[min(len(xs) - 1, -(-len(xs) * 95 // 100) - 1)]          # nearest rank
            q = Decimal("0.000001")
            self.store.add_dry_figure(run_id, pool, provider, role, len(xs), mean.quantize(q), p95.quantize(q))
            res.figures.append({"pool": pool, "provider": provider, "role": role, "samples": len(xs)})
