"""Errors shared by the browser worker and its client."""


class BrowserCommandError(RuntimeError):
    """The worker handled the request but the browser operation failed."""


class BrowserRetriesExhausted(BrowserCommandError):
    """All attempts failed and the browser worker needs to be replaced."""
