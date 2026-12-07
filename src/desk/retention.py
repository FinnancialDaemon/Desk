"""Submission retention (desk.md section 3, O4). The number of days is the owner's: with `retention_days` unset the code refuses
and deletes nothing. Only finished submissions are deleted (never `queued` or `analyzing`), never a row still inside the quota
window (that would give the user their quota back), and nothing else is touched (run, usage, processed stay). Owner role only:
`desk_run` and `desk_intake` have no DELETE."""
from __future__ import annotations

from datetime import timedelta

from .errors import Refused

FINISHED = ("discarded", "rejected", "approved", "invalid", "not_covered", "refused_quota")


def cutoff(settings, now):
    days, window = settings.get("retention_days"), settings.get("quota_window_hours")
    if days is None:
        raise Refused("missing_setting:retention_days", "the retention in days is the owner's number: desk settings set retention_days N")
    if window is None:
        raise Refused("missing_setting:quota_window_hours", "the quota window must be set so a prune cannot reset a user's quota")
    return now - max(timedelta(days=days), timedelta(hours=window))


def prune(settings, store, now, dry_run: bool = False) -> int:
    return store.prune_submissions(cutoff(settings, now), FINISHED, dry_run)
