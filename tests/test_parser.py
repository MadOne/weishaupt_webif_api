"""Tests for the HTML parsing and normalization logic."""

import logging
from typing import TYPE_CHECKING

import pytest
from bs4 import BeautifulSoup

from weishaupt_webif_api import WebifConnection, WeishauptWebifError
from weishaupt_webif_api.api import (
    _normalize_raw_value,
    denormalize_webif_category,
    normalize_webif_category,
)
from weishaupt_webif_api.const import MIN_DATA_COLUMNS
from weishaupt_webif_api.translation import WEBIF_CATEGORY_MAP

if TYPE_CHECKING:
    from collections.abc import Callable


def test_get_values_parsing(
    api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Verify that the parser correctly extracts and cleans values from HTML."""
    html_content = load_fixture("info_statistik.html")
    soup = BeautifulSoup(html_content, "html.parser")

    cols = soup.find_all("div", class_="col-3")
    assert len(cols) >= MIN_DATA_COLUMNS

    values = api._get_values(cols[2])  # noqa: SLF001

    assert len(values) > 0
    for val in values.values():
        assert val is not None
        assert not any(unit in val for unit in ["°C", "KWh", "BAR"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.6m3/h", "1.6"),
        ("11.5 °C", "11.5"),
        ("-5.0 °C", "-5.0"),
        ("0.898 KWh", "0.898"),
        ("7702 h", "7702"),
        ("80 %", "80"),
        ("2163 rpm", "2163"),
        ("10.3 BAR", "10.3"),
        ("5.0 K", "5.0"),
        ("4.1 KW", "4.1"),
        ("--", None),
        ("Modus Kühlen", "Modus Kühlen"),
        ("Absenkung heizen", "Absenkung heizen"),
        ("PV Optimierung", "PV Optimierung"),
        ("RMHA-10", "RMHA-10"),
    ],
)
def test_normalize_raw_value_suffix_stripping(
    raw: str,
    expected: str | None,
) -> None:
    """Only strip trailing measurement units from numeric prefixes and map '--'."""
    assert _normalize_raw_value(raw) == expected


def test_get_values_skips_unknown_keys_and_warns_once(
    api: WebifConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown keys are logged once and skipped without breaking sibling keys."""
    html = (
        "<div>"
        '<div class="nav-link browseobj"><h5>Außentemperatur</h5>11.5 °C</div>'
        '<div class="nav-link browseobj"><h5>Unbekannter Sensor</h5>42 °C</div>'
        '<div class="nav-link browseobj"><h5>Vorlaufsolltemperatur</h5>--</div>'
        '<div class="nav-link browseobj"><h5>Betrieb</h5>Modus Kühlen</div>'
        "</div>"
    )
    soup = BeautifulSoup(html, "html.parser")
    div = soup.find("div")
    assert div is not None

    with caplog.at_level(logging.WARNING):
        first = api._get_values(div)  # noqa: SLF001
        second = api._get_values(div)  # noqa: SLF001

    expected = {
        "outside_temperature": "11.5",
        "flow_target_temperature": None,
        "operating_mode": "Modus Kühlen",
    }
    assert first == expected
    assert second == expected
    unknown_warnings = [
        rec for rec in caplog.records if "Unbekannter Sensor" in rec.message
    ]
    assert len(unknown_warnings) == 1


def test_postprocess_values_sync_handles_none_and_aus(
    api: WebifConnection,
) -> None:
    """Sync _postprocess_values converts 'Aus' and None/'--' request to '0'."""
    api._values["Info"] = {  # noqa: SLF001
        "heat_pump": {
            "actual_power": "Aus",
            "target_power": "Aus",
            "request": None,
        },
    }

    api._postprocess_values()  # noqa: SLF001

    assert api.get_value("heat_pump", "actual_power") == "0"
    assert api.get_value("heat_pump", "target_power") == "0"
    assert api.get_value("heat_pump", "request") == "0"


def test_denormalize_webif_category_roundtrip() -> None:
    """Reverse category map round-trips all categories and rejects unknowns."""
    for raw, normalized in WEBIF_CATEGORY_MAP.items():
        assert normalize_webif_category(raw) == normalized
        assert denormalize_webif_category(normalized) == raw

    with pytest.raises(WeishauptWebifError, match="Unknown normalized WebIF category"):
        denormalize_webif_category("not_a_category")
