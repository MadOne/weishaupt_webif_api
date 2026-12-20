"""Exception definitions for the Weishaupt WebIF API."""


class WeishauptWebifError(Exception):
    """Base class for all library errors."""


class McuResourceError(WeishauptWebifError):
    """Raised when the MCU is under memory pressure or rendering fails."""


class SessionExpiredError(WeishauptWebifError):
    """Raised when the session cookie is no longer valid."""


class ConnectionTimeoutError(WeishauptWebifError):
    """Raised when a request to the web server times out."""


class CooldownActiveError(WeishauptWebifError):
    """Raised when a request is skipped because a cooldown period is active."""

    def __init__(self, retry_after: float) -> None:
        """Initialize with the remaining cooldown duration in seconds."""
        self.retry_after = retry_after
        super().__init__(f"WebIF cooldown active; retry after {retry_after:.1f}s")
