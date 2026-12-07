"""Gate checks before any model call (desk.md section 5 step 1). Each refusal names a `stop_reason` the run record stores."""
from __future__ import annotations

from .errors import Refused


def check_real(settings, profile, store, host) -> None:
    if profile is None:
        raise Refused("no_profile", "no active Validator profile (the owner's thresholds; no defaults)")
    settings.require_run()                      # missing_setting:<name>
    if not store.has_dry_run():
        raise Refused("no_dry_run", "no dry run exists: run `desk run --dry-run --sample N` at the shell first")
    _vendors(settings, host)
    _metering(settings, host)


def check_dry(settings, profile, host) -> None:
    """A dry run measures the cost the caps are set from, so caps and quotas are not required, but the profile, two different vendors
    and a host that reports usage are."""
    if profile is None:
        raise Refused("no_profile", "no active Validator profile")
    _vendors(settings, host)
    if not getattr(host, "reports_usage", False):
        raise Refused("unmetered_host", "a dry run needs a host that reports usage")


def _vendors(settings, host=None):
    a, b = settings.vendors()
    if a == b:
        raise Refused("same_vendor", "the Analyst and the Counsel must be different vendors (F2)")
    hv = getattr(host, "vendors", None)
    if hv is not None and tuple(hv()) != (a, b):
        raise Refused("host_vendor_mismatch", "the configured hosts serve other vendors than analyst_vendor and counsel_vendor")


def _metering(settings, host):
    if not getattr(host, "reports_usage", False) and settings.get("unmetered_ok") is not True:
        raise Refused("unmetered_host", "the agent host cannot report usage and unmetered_ok is not recorded")
