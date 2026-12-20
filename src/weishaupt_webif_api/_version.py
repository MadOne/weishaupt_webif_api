"""Version metadata for weishaupt-webif-api."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("weishaupt-webif-api")
except PackageNotFoundError:
    __version__ = "0.2.0"
