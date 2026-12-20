"""Common fixtures for Weishaupt WebIF API tests."""

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from weishaupt_webif_api import WebifConnection

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable


@pytest.fixture
def load_fixture() -> Callable[[str], str]:
    """Fixture that returns a helper function to load HTML files.

    The helper loads files from the tests/fixtures directory.
    """

    def _load(filename: str) -> str:
        path = Path(__file__).parent / "fixtures" / filename
        with path.open("r", encoding="utf-8") as f:
            return f.read()

    return _load


@pytest.fixture
async def api(tmp_path: Path) -> AsyncGenerator[WebifConnection]:
    """Fixture for a default (legacy 0.1.4-compatible) WebifConnection."""
    conn = WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
    )
    yield conn
    await conn.close()


@pytest.fixture
async def normalized_api(tmp_path: Path) -> AsyncGenerator[WebifConnection]:
    """Fixture for a normalized-mode WebifConnection during testing."""
    conn = WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
        normalized=True,
    )
    yield conn
    await conn.close()
