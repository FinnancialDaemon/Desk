"""The agent-host interface (IF-S22). The real host (an LLM agent runner with an allow-list, run as the Desk's OS user, outbound HTTPS
from the host only) is NOT built here; tests use a fake. Usage is what the HOST reports (unverified for any real host).

A session gets a prompt (stdin in the real host) and a Toolkit handle with read-only tools. It has no shell, no write route and no
network of its own (IF-X4); that is the host's allow-list to enforce, and the Desk's own code never passes it anything else."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from .errors import DeskError


@dataclass(frozen=True)
class Usage:
    tokens_in: int | None
    tokens_out: int | None
    cost: Decimal | None            # None: the host could not price the call


@dataclass(frozen=True)
class HostResult:
    text: str
    usage: Usage | None             # None: the host did not report


class AgentHost(Protocol):
    reports_usage: bool

    def run_session(self, role: str, vendor: str, prompt: str, tools) -> HostResult: ...


class HostStop(DeskError):
    """The host stops the run cleanly: `rate_limited` (never retried), `host_timeout`, `host_failed`, `unmetered_host`. The candidate in
    progress is abandoned and stays pending, like a cap stop; `stop_reason` is what the run record stores. Messages never hold model text,
    host output or a credential."""
    code = "host_stop"

    def __init__(self, stop_reason: str, reason: str = ""):
        super().__init__(reason or stop_reason)
        self.stop_reason = stop_reason
