"""Tests for the HTML parsing and normalization logic."""

import logging
from typing import TYPE_CHECKING

import pytest
from bs4 import BeautifulSoup

from weishaupt_webif_api import (
    WEBIF_CATEGORY_MAP,
    WebifConnection,
    WeishauptWebifError,
    denormalize_webif_category,
    normalize_webif_category,
    normalize_webif_key,
)
from weishaupt_webif_api.api import _normalize_raw_value
from weishaupt_webif_api.const import MIN_DATA_COLUMNS

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.parametrize(
    ("fixture_name", "expected_count"),
    [
        ("info_hk1.html", 6),
        ("info_wp.html", 41),
        ("info_2wez.html", 7),
        ("info_statistik.html", 12),
    ],
)
@pytest.mark.asyncio
async def test_get_values_parsing(
    api: WebifConnection,
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
    fixture_name: str,
    expected_count: int,
) -> None:
    """Verify parser extracts expected key counts and strips units in both modes."""
    html_content = load_fixture(fixture_name)
    soup = BeautifulSoup(html_content, "html.parser")

    cols = soup.find_all("div", class_="col-3")
    assert len(cols) >= MIN_DATA_COLUMNS

    for conn in (api, normalized_api):
        values = conn._get_values(cols[2])  # noqa: SLF001

        assert len(values) == expected_count
        for val in values.values():
            if val is not None:
                assert not any(
                    val.endswith(unit)
                    for unit in ("°C", "KWh", "KW", "BAR", "m3/h", "rpm", "%")
                )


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
    expected_legacy = "--" if raw.strip() == "--" else expected
    assert _normalize_raw_value(raw, keep_dash=True) == expected_legacy


@pytest.mark.asyncio
async def test_get_values_skips_unknown_keys_and_warns_once(
    api: WebifConnection,
    normalized_api: WebifConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Normalized mode warns/skips unknown keys; legacy mode keeps raw German keys."""
    html = (
        "<div>"
        '<div class="nav-link browseobj">no heading</div>'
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
        first = normalized_api._get_values(div)  # noqa: SLF001
        second = normalized_api._get_values(div)  # noqa: SLF001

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

    legacy_values = api._get_values(div)  # noqa: SLF001
    assert legacy_values == {
        "Außentemperatur": "11.5",
        "Unbekannter Sensor": "42",
        "Vorlaufsolltemperatur": "--",
        "Betrieb": "Modus Kühlen",
    }


@pytest.mark.asyncio
async def test_dash_normalization_matches_between_live_and_mock(
    api: WebifConnection,
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Live HTML parsing and mock updates handle '--' consistently in both modes."""
    hk1_soup = BeautifulSoup(load_fixture("info_hk1.html"), "html.parser")
    wp_soup = BeautifulSoup(load_fixture("info_wp.html"), "html.parser")

    live_hk1_norm = normalized_api._get_values(  # noqa: SLF001
        hk1_soup.find_all("div", class_="col-3")[2],
    )
    live_wp_norm = normalized_api._get_values(  # noqa: SLF001
        wp_soup.find_all("div", class_="col-3")[2],
    )
    mock_norm = await normalized_api.update_all_mock(["heating_circuit1", "heat_pump"])

    assert live_hk1_norm["flow_target_temperature"] is None
    assert mock_norm["heating_circuit1"]["flow_target_temperature"] is None
    assert live_wp_norm["fault_message"] is None
    assert mock_norm["heat_pump"]["fault_message"] is None

    live_hk1_legacy = api._get_values(  # noqa: SLF001
        hk1_soup.find_all("div", class_="col-3")[2],
    )
    live_wp_legacy = api._get_values(  # noqa: SLF001
        wp_soup.find_all("div", class_="col-3")[2],
    )
    mock_legacy = await api.update_all_mock(["Heizkreis1", "Waermepumpe"])

    assert live_hk1_legacy["Vorlaufsolltemperatur"] == "--"
    assert mock_legacy["Heizkreis1"]["Vorlaufsolltemperatur"] == "--"
    assert live_wp_legacy["Störmeldung"] == "--"
    assert mock_legacy["Waermepumpe"]["Störmeldung"] == "--"


@pytest.mark.asyncio
async def test_postprocess_values_sync_handles_none_and_aus(
    api: WebifConnection,
    normalized_api: WebifConnection,
) -> None:
    """Sync _postprocess_values normalizes 'Aus' and '--'/None in both modes."""
    normalized_api._values["Info"] = {  # noqa: SLF001
        "heat_pump": {
            "actual_power": "Aus",
            "target_power": "Aus",
            "request": None,
        },
    }
    normalized_api._postprocess_values()  # noqa: SLF001
    assert normalized_api.get_value("heat_pump", "actual_power") == "0"
    assert normalized_api.get_value("heat_pump", "target_power") == "0"
    assert normalized_api.get_value("heat_pump", "request") == "0"

    api._values["Info"] = {  # noqa: SLF001
        "Waermepumpe": {
            "Ist Leistung": "Aus",
            "Soll Leistung": "Aus",
            "Anforderung": "--",
        },
    }
    api._postprocess_values()  # noqa: SLF001
    assert api.get_value("Waermepumpe", "Ist Leistung") == "0"
    assert api.get_value("Waermepumpe", "Soll Leistung") == "0"
    assert api.get_value("Waermepumpe", "Anforderung") == "0"


def test_denormalize_webif_category_roundtrip() -> None:
    """Reverse category map round-trips all categories and rejects unknowns."""
    for raw, normalized in WEBIF_CATEGORY_MAP.items():
        assert normalize_webif_category(raw) == normalized
        assert denormalize_webif_category(normalized) == raw

    with pytest.raises(WeishauptWebifError, match="Unknown normalized WebIF category"):
        denormalize_webif_category("not_a_category")

    with pytest.raises(WeishauptWebifError, match="Unknown WebIF category"):
        normalize_webif_category("Unbekannt")

    with pytest.raises(WeishauptWebifError, match="Unknown WebIF key"):
        normalize_webif_key("Unbekannter Schlüssel")


@pytest.mark.asyncio
async def test_normalize_values_raises_on_unknown_mock_key(
    normalized_api: WebifConnection,
) -> None:
    """_normalize_values raises WeishauptWebifError for unknown mock keys."""
    with pytest.raises(WeishauptWebifError, match="Unknown WebIF key"):
        normalized_api._normalize_values({"Unbekannter Schlüssel": "1"})  # noqa: SLF001
