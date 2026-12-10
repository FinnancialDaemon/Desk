"""Admission check (desk.md section 5). Enabling submissions, and creating any `submit` token, is refused unless
`quota_per_user x count(submit tokens) x measured cost per submission <= submission pool cap`, per provider. Measured cost is the
latest dry run's p95 per role and provider (proposed: the p95, not the mean). No dry run: refused.
Caps are per UTC day while the quota has its own window; the formula treats one quota window as one cap period (flagged in the report)."""
from __future__ import annotations

from decimal import Decimal

from .errors import Refused


def cost_per_submission(figures: list[dict]) -> dict[str, Decimal]:
    """provider -> sum of p95 over the roles that run on that provider, from the 'submission' pool figures."""
    out: dict[str, Decimal] = {}
    for f in figures:
        if f["pool"] == "submission":
            out[f["provider"]] = out.get(f["provider"], Decimal(0)) + Decimal(f["p95_cost"])
    return out


def check(settings, store, n_submit_tokens: int) -> list[str]:
    """Problems (empty = admitted). Raises Refused only for the two structural cases (no dry run, no figures)."""
    fig = store.latest_dry_figures()
    if not fig:
        raise Refused("no_dry_run", "admission needs a dry run's measured cost; none exists")
    per = cost_per_submission(fig)
    if not per:
        raise Refused("no_dry_run_figures", "the latest dry run measured no submission-pool candidate")
    quota = settings.int("quota_per_user")
    problems = []
    for provider, cost in sorted(per.items()):
        cap = settings.cap("submission", provider)
        need = quota * n_submit_tokens * cost
        if need > cap:
            problems.append(f"{provider}: quota {quota} x tokens {n_submit_tokens} x p95 {cost} = {need} exceeds the submission cap {cap}")
    return problems


def enable_submissions(settings, store) -> None:
    problems = check(settings, store, store.count_submit_tokens())
    if problems:
        raise Refused("admission", "; ".join(problems))
    settings.set("submissions_enabled", True)


def token_admission(settings, store):
    """A callable for TokenService.create(admission=...): refuses a new submit token that would break the product."""
    def run(n_after: int):
        problems = check(settings, store, n_after)
        if problems:
            raise Refused("admission", "; ".join(problems))
    return run
