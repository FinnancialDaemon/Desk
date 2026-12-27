"""The read-only Toolkit (IF-S21) the model sessions use, and the stdio loop of the tool process (a child of the run job; the agent
host talks to it over a pipe). Every tool is a GET over an EvidenceSource; there is no write route, no shell, no file access, no
network of its own here. The read tokens live in the source (inside the tool process), never in a prompt and never in a result.
News text is returned marked `untrusted` (R11)."""
from __future__ import annotations

import json
import re

from .errors import DeskError, FeederError, NotFound

SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}\Z")
MAX_LINE = 4096
TOOLS = ("get_instrument", "get_bars", "get_quote", "get_earnings", "get_adjustments", "get_news", "list_ideas")


class ToolError(DeskError):
    code = "tool_error"


class Toolkit:
    names = TOOLS

    def __init__(self, source):
        self._source = source

    def call(self, name: str, args: dict | None = None):
        args = args or {}
        if name not in TOOLS:
            raise ToolError("unknown tool")
        if name == "list_ideas":
            if args:
                raise ToolError("list_ideas takes no arguments")
            ideas = []
            for i in self._source.ideas():      # D85: rows carry their class
                row = {"idea_id": str(i.get("idea_id")),
                       "symbol": str(i.get("symbol"))}
                if i.get("horizon"):
                    row["horizon"] = str(i["horizon"])
                ideas.append(row)
            return {"ideas": ideas}
        if set(args) - {"symbol", "n"} or not isinstance(args.get("symbol"), str) or not SYMBOL_RE.fullmatch(args["symbol"]):
            raise ToolError("arguments: {symbol: TICKER}")
        s = args["symbol"]
        try:
            if name == "get_instrument":
                return self._source.instrument(s)
            if name == "get_bars":
                n = args.get("n", 30)
                if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 250:
                    raise ToolError("n must be an integer from 1 to 250")
                return {"bars": self._source.bars(s, n)[-n:]}
            if name == "get_quote":
                return self._source.quote(s) or {}
            if name == "get_earnings":
                return self._source.earnings(s)
            if name == "get_adjustments":
                return {"adjustments": self._source.adjustments(s)}
            return {"untrusted": True, "items": [{"title": str(n.get("title", "")), "text": str(n.get("text", "")), "untrusted": True}
                                                  for n in self._source.news(s)]}
        except NotFound:
            raise ToolError("not found") from None
        except FeederError:
            raise ToolError("the data service is unavailable") from None


def serve_stdio(toolkit: Toolkit, instream, outstream) -> int:
    """JSON lines: {"id", "tool", "args"} -> {"id", "result"} or {"id", "error"}. Returns the number of requests served."""
    n = 0
    for line in instream:
        n += 1
        rid = None
        try:
            if len(line) > MAX_LINE:
                raise ToolError("request too long")
            req = json.loads(line)
            if not isinstance(req, dict) or set(req) - {"id", "tool", "args"}:
                raise ToolError("bad request")
            rid = req.get("id")
            out = {"id": rid, "result": toolkit.call(req.get("tool"), req.get("args"))}
        except ToolError as e:
            out = {"id": rid, "error": e.reason}
        except ValueError:
            out = {"id": rid, "error": "bad request"}
        outstream.write(json.dumps(out) + "\n")
        outstream.flush()
    return n
