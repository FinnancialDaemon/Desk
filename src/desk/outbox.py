"""The filing outbox (desk.md section 8, IF-S24). `<home>/outbox/<run_id>-<n>.bundle.json`, write-once (a temp file linked into place:
an existing name is never replaced), mode 440. Receipts are written by the Hub's ingest job into `<home>/receipts/<bundle_sha256>.receipt`
(first word: ingested | duplicate | rejected:<code>). A bundle with no receipt is re-offered by being left in place; the Desk never
rewrites a bundle. Desk and Hub exchange only these files."""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from .bundle import file_bytes
from .canon import sha256_bytes
from .errors import DeskError

NAME_RE = re.compile(r"^([0-9a-f\-]{36})-(\d+)\.bundle\.json\Z")


class Outbox:
    def __init__(self, home: Path):
        self.dir, self.receipts = Path(home) / "outbox", Path(home) / "receipts"

    def write(self, run_id: str, n: int, bundle: dict, instance_id: str) -> tuple[Path, str]:
        data, sha = file_bytes(bundle, instance_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        final = self.dir / f"{run_id}-{n}.bundle.json"
        tmp = self.dir / f".tmp-{uuid.uuid4().hex}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o440)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            try:
                os.link(tmp, final)             # fails if `final` exists: write-once
            except FileExistsError:
                raise DeskError("a bundle with this name already exists; the Desk never rewrites a bundle") from None
        finally:
            os.unlink(tmp)
        return final, sha

    def bundles(self) -> list[Path]:
        return sorted(p for p in self.dir.glob("*.bundle.json") if NAME_RE.match(p.name)) if self.dir.exists() else []

    def receipt(self, bundle_sha256: str) -> str | None:
        """The receipt's result word. The Hub writes canonical JSON {bundle_sha256, result, at, file}; a plain `<word>` file is accepted too."""
        f = self.receipts / f"{bundle_sha256}.receipt"
        if not f.exists():
            return None
        text = f.read_text().strip()
        if text.startswith("{"):
            try:
                r = json.loads(text).get("result")
            except ValueError:
                return None
            return r if isinstance(r, str) and r else None
        return text.split()[0] if text else None

    def status(self, path: Path) -> str:
        """'pending' (no receipt), or the receipt's word."""
        data = path.read_bytes()
        try:
            sha = json.loads(data)["envelope"]["bundle_sha256"]
        except (ValueError, KeyError, TypeError):
            sha = sha256_bytes(data)             # the Hub's rule for an unusable envelope
        return self.receipt(sha) or "pending"

    def pending(self) -> list[Path]:
        return [p for p in self.bundles() if self.status(p) == "pending"]

    def reconcile(self, store) -> int:
        """Record a Hub rejection in `processed` as `bundle:<sha>` (insert-only; the Desk never re-files the same bundle). Returns the count."""
        n = 0
        for p in self.bundles():
            st = self.status(p)
            if st.startswith("rejected:"):
                env = json.loads(p.read_bytes())["envelope"]
                run_id = NAME_RE.match(p.name).group(1)
                run = store.get_run(run_id)
                if run:
                    store.mark_processed(f"bundle:{env['bundle_sha256']}", run["profile_hash"], run_id, st)
                    n += 1
        return n
