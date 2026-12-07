"""Errors. Messages never echo secrets, tokens or model text."""


class DeskError(Exception):
    """Base class; `code` is a fixed vocabulary word."""
    code = "error"

    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


class Refused(DeskError):
    """The code refuses to act and names what is missing. `stop_reason` is what a run record stores."""
    code = "refused"

    def __init__(self, stop_reason: str, reason: str = ""):
        super().__init__(reason or stop_reason)
        self.stop_reason = stop_reason


class ConfigError(DeskError):
    code = "config"


class FeederError(DeskError):
    """A read of a Server service failed with anything but 404: the run ends complete=false."""
    code = "feeder_unavailable"


class NotFound(DeskError):
    """A Server service answered 404 for this symbol."""
    code = "not_found"
