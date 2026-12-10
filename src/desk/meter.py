"""The budget gate (desk.md section 5, "Budget gate"). Before EACH model call `check` compares the candidate's pool and provider cap
with `usage` for the current UTC day, and the run's total with `per_run_cap`; at a cap it raises CapStop and the run ends cleanly.
Pools never borrow: a candidate is only ever checked against, and charged to, its own pool. Unused cap does not carry over (the
period is one UTC day and nothing accumulates). A call whose usage cannot be read is charged `per_call_max_cost`, never zero.
Cap check is conservative: it stops when used + per_call_max_cost would exceed the cap, because the price is unknown before the call."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .errors import DeskError
from .host import Usage


class CapStop(DeskError):
    code = "cap"

    def __init__(self, stop_reason: str):
        super().__init__(stop_reason)
        self.stop_reason = stop_reason


def day_start(now: datetime) -> datetime:
    n = now.astimezone(timezone.utc)
    return n.replace(hour=0, minute=0, second=0, microsecond=0)


class Meter:
    def __init__(self, store, settings, clock, run_id: str, enforce_caps: bool = True):
        self.store, self.settings, self.clock, self.run_id, self.enforce = store, settings, clock, run_id, enforce_caps

    def check(self, pool: str, provider: str) -> None:
        if not self.enforce:
            return
        per_call = self.settings.dec("per_call_max_cost")
        used = self.store.usage_sum(pool, provider, day_start(self.clock.now()))
        if used + per_call > self.settings.cap(pool, provider):
            raise CapStop(f"cap:{pool}:{provider}")
        if self.store.run_usage_sum(self.run_id) + per_call > self.settings.dec("per_run_cap"):
            raise CapStop("per_run_cap")

    def record(self, role: str, pool: str, provider: str, candidate_ref: str, usage: Usage | None) -> Decimal:
        """Writes the usage row; returns the cost charged."""
        if usage is not None and usage.cost is not None:
            cost, tin, tout = usage.cost, usage.tokens_in, usage.tokens_out
        else:
            cost, tin, tout = self.settings.dec("per_call_max_cost"), None, None
        self.store.add_usage(self.run_id, role, pool, provider, candidate_ref, tin, tout, cost, self.clock.now())
        return cost
