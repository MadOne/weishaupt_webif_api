"""Asynchronous API for Weishaupt WebIF (Heat Pumps)."""

import logging

from ._version import __version__
from .api import (
    CommunicationStats,
    WebifConnection,
    denormalize_webif_category,
    normalize_webif_category,
    normalize_webif_key,
)
from .const import EXPECTED_COUNTS, ColoredFormatter, Info
from .exceptions import (
    ConnectionTimeoutError,
    CooldownActiveError,
    McuResourceError,
    SessionExpiredError,
    WeishauptWebifError,
)
from .translation import WEBIF_CATEGORY_MAP, WEBIF_KEY_MAP

__all__ = [
    "EXPECTED_COUNTS",
    "WEBIF_CATEGORY_MAP",
    "WEBIF_KEY_MAP",
    "ColoredFormatter",
    "CommunicationStats",
    "ConnectionTimeoutError",
    "CooldownActiveError",
    "Info",
    "McuResourceError",
    "SessionExpiredError",
    "WebifConnection",
    "WeishauptWebifError",
    "__version__",
    "denormalize_webif_category",
    "normalize_webif_category",
    "normalize_webif_key",
]

logging.getLogger(__name__).addHandler(logging.NullHandler())
