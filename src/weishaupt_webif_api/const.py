"""Constants and formatters for the Weishaupt WebIF API."""

import logging
import re
from typing import ClassVar


class ColoredFormatter(logging.Formatter):
    """Custom logging formatter that applies ANSI color codes to output.

    Designed to improve visibility of log levels in terminal environments.
    """

    grey = "\x1b[38;21m"
    blue = "\x1b[34m"
    yellow = "\x1b[33m"
    red = "\x1b[31m"
    bold_red = "\x1b[31;1m"
    reset = "\x1b[0m"
    format_str = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

    FORMATS: ClassVar[dict[int, str]] = {
        logging.DEBUG: grey + format_str + reset,
        logging.INFO: blue + format_str + reset,
        logging.WARNING: yellow + format_str + reset,
        logging.ERROR: red + format_str + reset,
        logging.CRITICAL: bold_red + format_str + reset,
    }

    def __init__(self) -> None:
        """Initialize pre-built logging formatters for each log level."""
        super().__init__(self.format_str)
        self._formatters: dict[int, logging.Formatter] = {
            level: logging.Formatter(fmt) for level, fmt in self.FORMATS.items()
        }
        self._default_formatter = logging.Formatter(self.format_str)

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record with ANSI color codes."""
        formatter = self._formatters.get(record.levelno, self._default_formatter)
        return formatter.format(record)


UNIT_SUFFIX_RE = re.compile(
    r"^([+-]?\d+(?:[.,]\d+)?)\s*(?:m3/h|KWh|KW|°C|BAR|rpm|%|K|h)$",
)

MIN_STACK_LENGTH = 38
TOKEN_START = 22
TOKEN_END = 26
MIN_DATA_COLUMNS = 3
TOKEN_HEX_RE = re.compile(r"^[0-9A-Fa-f]{4}$")

# The 4-hex-digit token in these stack strings is device specific (it appears
# in the WebIF page's own navigation links / address bar). It is substituted at
# runtime from the configured token via str.format(token=...), so it must not
# be hardcoded here.
INFO_HEADER = "0C00000100000000008000{token}010002000301"
#              0C00000100000000008000 F9AF  010002000301

# Reference/fallback category mapping used for category validation and mock
# data; real per-device second-level stack codes are discovered at runtime.
Info = {
    "Heizkreis": "0C000C1900000000000000{token}020003000401",
    "Heizkreis1": "0C000C1900000000000000{token}020003000401",
    "Heizkreis2": "0C000C1900000000000000{token}020003000401",
    "Heizkreis3": "0C000C1900000000000000{token}020003000401",
    "Heizkreis4": "0C000C1900000000000000{token}020003000401",
    "Heizkreis5": "0C000C1900000000000000{token}020003000401",
    "Waermepumpe": "0C000C2200000000000000{token}020003000401",
    "2WEZ": "0C000C2300000000000000{token}020003000401",
    "Statistik": "0C000C2700000000000000{token}020003000401",
}

# The second-level stack codes above differ between WEM models, so they are
# discovered at runtime from the Info menu's own navigation links. This maps the
# German menu label (as shown in the WebIF) to the internal category key.
NAV_LABEL_TO_CATEGORY = {
    "Heizkreis": "Heizkreis",
    "Heizkreis 1": "Heizkreis1",
    "Heizkreis 2": "Heizkreis2",
    "Heizkreis 3": "Heizkreis3",
    "Heizkreis 4": "Heizkreis4",
    "Heizkreis 5": "Heizkreis5",
    "Wärmepumpe": "Waermepumpe",
    "2. WEZ": "2WEZ",
    "Statistik": "Statistik",
}

EXPECTED_COUNTS = {
    "Heizkreis": 6,
    "Heizkreis1": 6,
    "Heizkreis2": 6,
    "Heizkreis3": 6,
    "Heizkreis4": 6,
    "Heizkreis5": 6,
    "Waermepumpe": 41,
    "2WEZ": 7,
    "Statistik": 12,
}
