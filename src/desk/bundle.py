"""The `desk-bundle/1` bundle (registrar-hub.md section 12; Registrar's `hub_bundle.py` is the contract). One bundle per candidate:
{"envelope": {instance_id, count, bundle_sha256}, "bundle": {schema, idea, drafts, verdicts, thesis}}; bundle_sha256 is the sha256 of
the canonical JSON of the `bundle` member; count = 1 + drafts + verdicts + (thesis ? 1 : 0).

Privacy: the bundle carries no token name, no submission id and no user identifier. A user candidate gets a random idea id."""
from __future__ import annotations

import copy

from .canon import canonical, sha256_obj
from .errors import DeskError

FORMAT = "desk-bundle/1"
UNFILEABLE = {"V12", "V1", "V2", "PROFILE"}      # a draft failing one of these cannot be represented in a bundle (Hub would reject it)


def fileable(report: dict) -> bool:
    """True when the draft body can be filed as written: it passed the structure and price-order checks the Hub repeats."""
    return not any(r["rule"] in UNFILEABLE and not r["passed"] for r in report["rules"])


def placeholder_body(report: dict) -> dict:
    """A DISCARD stand-in for a draft that cannot be filed as written. The model's own text is not kept (IF-S22: outputs are not
    logged beyond counts); the failed rule ids are."""
    failed = sorted(r["rule"] for r in report["rules"] if not r["passed"])
    return {"decision": "DISCARD", "reasons": ["invalid draft, not filed as written: " + ",".join(failed)]}


def filed_body(raw: dict | None, report: dict) -> dict:
    return copy.deepcopy(raw) if raw is not None and fileable(report) else placeholder_body(report)


def build(idea: dict, drafts: list[dict], verdicts: list[dict], thesis: dict | None) -> dict:
    """idea: {idea_id, origin, symbol, benchmark, plan_date, bars_as_of, visibility}.
    drafts: [{n, body, validator}] in order; verdicts: [{draft_n, round, verdict, concerns}];
    thesis: None or {draft_n, approved,
                    snapshot: {reference_price, bars_as_of}};
    plan, derived and evidence come from the draft.
    D85: the filed derived carries horizon_grades, one grade per horizon
    class (DAY/SHORT 1-3, SWING 5/10/15); Registrar-Hub stores one
    idea_grade row per class from it (separate repo, follow-up;
    D-2026-12-26-21 short-wins)."""
    iid = idea["idea_id"]
    if not drafts:
        raise DeskError("a bundle needs at least one draft")
    d_out = [{"draft_id": f"{iid}-d{d['n']}", "n": d["n"], "body": d["body"], "validator": d["validator"]} for d in drafts]
    v_out = [{"verdict_id": f"{iid}-v{i + 1}", "draft_id": f"{iid}-d{v['draft_n']}", "round": v["round"], "verdict": v["verdict"],
              "concerns": v["concerns"]} for i, v in enumerate(verdicts)]
    t_out = None
    if thesis is not None:
        d = next(x for x in drafts if x["n"] == thesis["draft_n"])
        plan = d["body"]["plan"]
        t_out = {"thesis_id": f"th-{iid}", "version": 1, "draft_id": f"{iid}-d{d['n']}", "plan": copy.deepcopy(plan),
                 "derived": copy.deepcopy(d["validator"]["derived"]), "snapshot": thesis["snapshot"],
                 "evidence": copy.deepcopy(d["body"].get("evidence", [])), "approved": thesis["approved"]}
    return {"schema": FORMAT, "idea": dict(idea), "drafts": d_out, "verdicts": v_out, "thesis": t_out}


def envelope(bundle: dict, instance_id: str) -> dict:
    n = 1 + len(bundle["drafts"]) + len(bundle["verdicts"]) + (1 if bundle["thesis"] else 0)
    return {"envelope": {"instance_id": instance_id, "count": n, "bundle_sha256": sha256_obj(bundle)}, "bundle": bundle}


def file_bytes(bundle: dict, instance_id: str) -> tuple[bytes, str]:
    """(file bytes, bundle_sha256). Canonical JSON for the whole file, so the bytes are deterministic."""
    env = envelope(bundle, instance_id)
    return canonical(env).encode("utf-8"), env["envelope"]["bundle_sha256"]
