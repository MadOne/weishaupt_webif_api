"""Tests for the Weishaupt WebIF API module."""

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx
from weishaupt_webif_api import McuResourceError, WebifConnection
from weishaupt_webif_api.api import MAX_CONSECUTIVE_INTEGRITY_FAILURES
from weishaupt_webif_api.const import (
    EXPECTED_COUNTS,
    INFO_HEADER,
    NAV_LABEL_TO_CATEGORY,
)

_STACK_ID = "F9AF"
_INFO_HEADER = INFO_HEADER.format(token=_STACK_ID)
_WP_CODE = f"0C000C2200000000000000{_STACK_ID}020003000401"
_STAT_CODE = f"0C000C2700000000000000{_STACK_ID}020003000401"
_OVERVIEW_HTML = (
    f'<html><a href="/settings_export.html?stack={_INFO_HEADER}">Info</a></html>'
)
_DISCOVERY_HTML = (
    "<html>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_WP_CODE}">'
    "<h5>Wärmepumpe</h5></a>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}">'
    "<h5>Statistik</h5></a>"
    "</html>"
)


def test_const_heating_circuit_mappings() -> None:
    """Verify EXPECTED_COUNTS and NAV_LABEL_TO_CATEGORY include HK1..HK5."""
    assert "Heizukreis1" not in EXPECTED_COUNTS
    for idx in range(1, 6):
        assert EXPECTED_COUNTS[f"Heizkreis{idx}"] == 6  # noqa: PLR2004
        assert NAV_LABEL_TO_CATEGORY[f"Heizkreis {idx}"] == f"Heizkreis{idx}"


@pytest.mark.asyncio
async def test_update_selective_success(
    api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Test fetching only a specific normalized category using an HTML fixture."""
    mock_html = load_fixture("info_statistik.html")

    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text=_DISCOVERY_HTML),
        )
        route = respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=mock_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        data = await api.update_all(["statistics"])

        assert route.called
        assert "statistics" in data
        assert len(data["statistics"]) > 0
        assert "heat_pump" not in data


@pytest.mark.asyncio
async def test_update_all_none_polls_only_discovered_categories(
    api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """When categories is None, poll only discovered stack codes."""
    wp_html = load_fixture("info_wp.html")
    stat_html = load_fixture("info_statistik.html")

    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text=_DISCOVERY_HTML),
        )
        wp_route = respx.get(url__regex=re.compile(r".*0C000C22.*")).mock(
            return_value=httpx.Response(200, text=wp_html),
        )
        stat_route = respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=stat_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        data = await api.update_all()

        assert wp_route.call_count == 1
        assert stat_route.call_count == 1
        assert set(data) == {"heat_pump", "statistics"}


@pytest.mark.asyncio
async def test_update_all_fails_when_token_autodetect_fails(
    api: WebifConnection,
) -> None:
    """Raise McuResourceError when token autodetection finds no token."""
    async with respx.mock:
        overview_route = respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text="<html>no links</html>"),
        )

        with pytest.raises(McuResourceError, match="autodetect"):
            await api.update_all(["statistics"])

        assert overview_route.call_count == 1
        assert api._token is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_update_all_clears_token_when_stack_discovery_empty(
    api: WebifConnection,
    tmp_path: Path,
) -> None:
    """Clear token, persist state, and raise McuResourceError if discovery is empty."""
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text="<html>no menu</html>"),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        with pytest.raises(McuResourceError, match="stack codes"):
            await api.update_all(["statistics"])

    assert api._token is None  # noqa: SLF001
    assert api._stack_codes == {}  # noqa: SLF001
    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] is None
    assert saved["stack_codes"] == {}


@pytest.mark.asyncio
async def test_fetch_category_data_skips_http_when_code_missing(
    api: WebifConnection,
) -> None:
    """Return None without issuing an HTTP request when stack code is missing."""
    api._initialized = True  # noqa: SLF001
    api._token = _STACK_ID  # noqa: SLF001
    api._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

    async with respx.mock(assert_all_called=False) as router:
        result = await api._fetch_category_data("heat_pump", _INFO_HEADER)  # noqa: SLF001

        assert result is None
        assert len(router.calls) == 0


@pytest.mark.asyncio
async def test_partial_and_total_failure_do_not_mask_with_stale_data(
    api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Drop stale failed keys on partial failure and raise on total failure."""
    wp_html = load_fixture("info_wp.html")
    stat_html = load_fixture("info_statistik.html")
    incomplete_html = '<html><div class="col-3"></div></html>'

    api._initialized = True  # noqa: SLF001
    api._token = _STACK_ID  # noqa: SLF001
    api._stack_codes = {  # noqa: SLF001
        "Waermepumpe": _WP_CODE,
        "Statistik": _STAT_CODE,
    }

    async with respx.mock:
        wp_route = respx.get(url__regex=re.compile(r".*0C000C22.*")).mock(
            side_effect=[
                httpx.Response(200, text=wp_html),
                httpx.Response(200, text=incomplete_html),
                httpx.Response(200, text=incomplete_html),
            ],
        )
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            side_effect=[
                httpx.Response(200, text=stat_html),
                httpx.Response(200, text=stat_html),
                httpx.Response(200, text=incomplete_html),
            ],
        )

        # Cycle 1: both succeed
        first = await api.update_all(["heat_pump", "statistics"])
        assert set(first) == {"heat_pump", "statistics"}
        assert api.get_value("heat_pump", "flow_temperature") is not None

        # Cycle 2: partial failure (heat_pump fails, statistics succeeds)
        second = await api.update_all(["heat_pump", "statistics"])
        assert set(second) == {"statistics"}
        assert api.get_value("heat_pump", "flow_temperature") is None
        assert api.get_value("statistics", "electrical_energy_day") is not None

        # Cycle 3: total failure on multi-category poll raises and invalidates state
        with pytest.raises(McuResourceError, match="All requested WebIF categories"):
            await api.update_all(["heat_pump", "statistics"])

        assert wp_route.call_count == 3  # noqa: PLR2004
        assert api._token is None  # noqa: SLF001
        assert api._stack_codes == {}  # noqa: SLF001


@pytest.mark.asyncio
async def test_consecutive_single_category_integrity_failures_invalidate_discovery(
    api: WebifConnection,
    tmp_path: Path,
) -> None:
    """Repeated single-category integrity failures invalidate token and stack codes."""
    empty_values_html = "<html>" + '<div class="col-3"></div>' * 3 + "</html>"

    api._initialized = True  # noqa: SLF001
    api._token = _STACK_ID  # noqa: SLF001
    api._stack_codes = {  # noqa: SLF001
        "Statistik": _STAT_CODE,
    }

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=empty_values_html),
        )

        for attempt in range(1, MAX_CONSECUTIVE_INTEGRITY_FAILURES):
            with pytest.raises(McuResourceError):
                await api.update_all(["statistics"])
            assert api._token == _STACK_ID  # noqa: SLF001
            assert api._consecutive_integrity_failures == attempt  # noqa: SLF001

        with pytest.raises(McuResourceError):
            await api.update_all(["statistics"])

    assert api._token is None  # noqa: SLF001
    assert api._stack_codes == {}  # noqa: SLF001
    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] is None
    assert saved["stack_codes"] == {}


@pytest.mark.asyncio
async def test_persistence_logic(tmp_path: Path) -> None:
    """Verify that cooldown, token, and stack codes persist to disk."""
    api = WebifConnection("10.10.1.225", "user", "pass", storage_path=tmp_path)

    api._cooldown_until = time.monotonic() + 300.0  # noqa: SLF001
    api._token = _STACK_ID  # noqa: SLF001
    api._stack_codes = {"Statistik": "CODE"}  # noqa: SLF001
    await api._save_state()  # noqa: SLF001

    api_new = WebifConnection("10.10.1.225", "user", "pass", storage_path=tmp_path)
    await api_new._load_state()  # noqa: SLF001

    assert api_new._cooldown_until > time.monotonic() + 298.0  # noqa: SLF001
    assert api_new._cooldown_until <= time.monotonic() + 300.0  # noqa: SLF001
    assert api_new._token == _STACK_ID  # noqa: SLF001
    assert api_new._stack_codes == {"Statistik": "CODE"}  # noqa: SLF001
    assert (tmp_path / "lwp_state.json").exists()


@pytest.mark.asyncio
async def test_login_redirection(api: WebifConnection) -> None:
    """Test that the API detects a redirect to login.html as an expired session."""
    async with respx.mock:
        respx.get(url__regex=re.compile(r".*settings_export.html.*")).mock(
            return_value=httpx.Response(303, headers={"Location": "/login.html"}),
        )
        respx.get(url__regex=re.compile(r".*login.html.*")).mock(
            return_value=httpx.Response(200, text='<html>name="pass"</html>'),
        )
        login_post = respx.post(url__regex=re.compile(r".*login.html.*")).mock(
            return_value=httpx.Response(303, headers={"Location": "/home.html"}),
        )
        respx.get(url__regex=re.compile(r".*home.html.*")).mock(
            return_value=httpx.Response(200),
        )

        with pytest.raises(McuResourceError):
            await api.update_all(["heating_circuit"])

        assert login_post.called


@pytest.mark.asyncio
async def test_stats_increment(api: WebifConnection) -> None:
    """Verify that stats increment correctly on integrity failure."""
    mock_html = "<html>" + '<div class="col-3"></div>' * 6 + "</html>"

    api._initialized = True  # noqa: SLF001
    api._token = _STACK_ID  # noqa: SLF001
    api._stack_codes = {  # noqa: SLF001
        "Statistik": _STAT_CODE,
    }

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=mock_html),
        )

        with pytest.raises(McuResourceError):
            await api.update_all(["statistics"])

        assert api.stats["requests"] == 1
        assert api.stats["successes"] == 0
        assert api.stats["integrity_failures"] == 1
