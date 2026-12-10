"""Test doubles: a scripted agent host (no LLM, no network)."""
import json
from decimal import Decimal

from desk.host import HostResult, Usage


class FakeHost:
    """replies: {role: [text | callable(prompt) -> text, ...]} consumed in order (the last one repeats). Records every call."""

    def __init__(self, replies, cost="1", reports_usage=True, usage=None):
        self.replies, self.reports_usage, self.cost, self.usage = replies, reports_usage, cost, usage
        self.calls = []
        self.idx = {}

    def run_session(self, role, vendor, prompt, tools):
        self.calls.append({"role": role, "vendor": vendor, "prompt": prompt, "tools": tools})
        seq = self.replies[role]
        i = self.idx.get(role, 0)
        self.idx[role] = i + 1
        r = seq[min(i, len(seq) - 1)]
        text = r(prompt) if callable(r) else r
        if isinstance(text, dict):
            text = json.dumps(text)
        if self.usage is not None:
            u = self.usage
        elif not self.reports_usage:
            u = None
        else:
            u = Usage(100, 50, Decimal(self.cost))
        return HostResult(text, u)
